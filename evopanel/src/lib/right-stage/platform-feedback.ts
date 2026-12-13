/** Parse platform tool JSON result and apply Right Stage feedback panel. */

import { syncEmployeeChatSendFromToolResult } from '../employee-chat-send-sync.js'
import { syncEmployeesRosterFromToolResult } from '../employees-roster-sync.js'
import { syncPanelAppearanceFromToolResult } from '../panel-appearance-sync.js'
import { openProgressFromPanelSet } from './open-progress-from-panel-set.js'
import {
  logRightStage,
  logRightStagePlatform,
  logRightStageTrigger,
} from './panel-set-debug-log.js'
import { getCurrentRightStageSessionKey } from './right-stage-scope.js'
// 【self-evolution-bot · 2026-11-20 · 第87轮 · 模型:deepseek-v4.1-flash-1017】
// 改了什么：自动开栏判据改为**优先问后端契约**（getCachedRightPanelContract），
// 下面两个 Set 退化为「后端契约还没拉到时」的兜底。
// 为什么：用户要求前后端不能各写一套。只把两份集合对齐仍是双写——后端加了
// 新动作、前端不改就静默漂移；改成读契约后，真源只剩后端一份。
import { getCachedRightPanelContract } from './right-panel-contract.js'
import { rightStageStore } from './right-stage-store.js'
import { normalizeRightStageKind, type RightStageSurface } from './right-stage-types.js'

/**
 * 自动展开白名单 —— 与后端 evoflow/stage/right_panel_kinds.py 同一份语义。
 *
 * 【self-evolution-bot · 2026-11-20 · 第87轮 · 模型:deepseek-v4.1-flash-1017】
 * 改了什么：把「哪些动作允许自动展开右栏」集中成两个常量，替代原先散在
 * shouldAutoOpenAction / EAGER_* 里的多串硬编码。
 * 为什么：同一规则曾在前后端各写一份且已漂移。此处是**前端只读副本**，
 * 真源在后端；后端不可达时前端仍用这份兜底，保证不会因为拉不到契约就
 * 退回「全部自动弹」的旧行为。
 *
 * 维护约定：改动必须同时改后端 right_panel_kinds.py，并在
 * backend/tests/test_platform_ui_feedback_open_stage.py 有对应断言。
 */
const AUTO_OPEN_ACTIONS = new Set([
  'employees.wake',
  'employees.dispatch',
  'employees.resume',
  'employees.chat_send',
  // 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
  // 改了什么：补进 employees.update / tasks.create / tasks.set_state。
  // 为什么：后端第88轮把这几个原本写死在 platform_ui_feedback 调用点里的写动作
  // 收进了真源 AUTO_OPEN_ACTIONS（同时把 employees.get/brief、tasks.get 移出自动开）。
  // 兜底表必须与后端同口径，否则「后端契约还没拉到的启动瞬间」两端口径打架。
  // 注：tasks.update 不存在于平台注册表（只有 tasks.set_state），已删，别再加回来。
  'employees.create',
  'employees.hire',
  'employees.update',
  'items.dispatch',
  'tasks.create',
  'tasks.set_state',
  'workflow.run',
  'workflow.resume',
  'workflow.recover',
])

/** 纯只读动作：只发通知卡，永不自动展开右栏。 */
const READ_ONLY_ACTIONS = new Set([
  'employees.get',
  'employees.brief',
  'employees.list',
  'employees.departments',
  'employees.org_status',
  'employees.board_overview',
  'employees.messages',
  'tasks.get',
  'tasks.list',
  'tasks.execution_trail',
  'items.get',
  'items.list',
  // 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
  // 改了什么：与后端 READ_ONLY_ACTIONS 同步补 9 条（注册表 risk=read 但先前未登记）。
  // 为什么：前后端动作表已有逐条对账门禁，不同步会红。
  'employees.bind_channel_poll',
  'employees.trail',
  'employees.worklog',
  'workflow.get',
  'workflow.list',
  'workflow.list_runs',
  'workflow.revisions',
  'workflow.run_status',
  'workflow.schema',
])

function safePreviewObj(raw: unknown): string {
  try {
    const o = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : null
    if (!o) return ''
    const pick: Record<string, unknown> = {}
    for (const k of [
      'ok',
      'action',
      'client_effect',
      'agent_code',
      'agentCode',
      'role_name',
      'name',
      'session_key',
      'sessionKey',
      'task_id',
      'taskId',
      'message',
      'queued',
      'ignored_caller_session_key',
    ]) {
      if (o[k] !== undefined) {
        const v = o[k]
        pick[k] =
          typeof v === 'string' && v.length > 160 ? `${v.slice(0, 160)}…` : v
      }
    }
    return JSON.stringify(pick)
  } catch {
    return ''
  }
}

export type PlatformFeedbackDetail = {
  label: string
  value: string
}

export type PlatformFeedbackOpenStage = {
  kind?: string
  title?: string
  layout?: string
  data?: Record<string, unknown> | null
}

export type PlatformFeedbackAction = {
  label: string
  route?: string
  external?: boolean
  /** 打开右栏进度面板（工作流 / 节点 / 员工），不跳路由 */
  openStage?: PlatformFeedbackOpenStage
  /** 工具结果到达时立刻展开右栏（如 workflow.run），无需再点 CTA */
  autoOpen?: boolean
}

export type PlatformUiFeedback = {
  kind: 'success' | 'warning' | 'error'
  verb?: string
  domain?: string
  entityType?: string
  entityLabel?: string
  entityId?: string | null
  icon?: string
  title: string
  subtitle?: string
  details?: PlatformFeedbackDetail[]
  actions?: PlatformFeedbackAction[]
  action?: string
  /** employees.bind_channel_begin — raw QR payload (URL or text for local encoder) */
  qrUrl?: string
  sessionId?: string
  channel?: string
  agentCode?: string
  bindStatus?: 'pending' | 'scanning' | 'bound' | 'failed' | 'expired'
}

export type PlatformRunEntry = PlatformUiFeedback & {
  id: string
  toolCallId?: string
  appliedAt: number
}

export type PlatformFeedbackSurfaceData = PlatformUiFeedback & {
  appliedAt?: number
}

export type RunOutcomesTab = 'artifacts' | 'platform'

export type PlatformFeedbackDecideInput = {
  runId: string
  userPinned: string | null
  dismissedKindsThisRun: ReadonlySet<string> | Iterable<string>
  currentKind: string | null
}

const DOMAIN_ENTITY_ZH: Record<string, string> = {
  knowledge: '知识库',
  workflow: '工作流',
  settings: '设置',
  agents: 'BOT',
  employees: 'BOT',
  tasks: '协作任务',
  items: '待办事项',
  skills: '技能',
  mcp: 'MCP 配置',
  automation: '定时任务',
  approvals: '审批',
  memory: '长期记忆',
  experience: '经验',
  verification: '验证轮次',
  diagnostics: '诊断',
  appearance: '界面外观',
}

/** 消息流 Action Result 卡片用的短域名 */
const DOMAIN_SHORT_ZH: Record<string, string> = {
  knowledge: '知识库',
  workflow: '工作流',
  settings: '设置',
  agents: 'BOT',
  employees: 'BOT',
  tasks: '任务',
  items: '待办',
  skills: '技能',
  mcp: 'MCP',
  automation: '自动化',
  approvals: '审批',
  memory: '记忆',
  experience: '经验',
  appearance: '外观',
}

/** 消息流卡片短标题（避免「创建「xxx」待办事项成功」过长） */
const CARD_TITLE_OVERRIDES: Record<string, string> = {
  'items.create': '已创建待办',
  'items.update': '已更新待办',
  'items.delete': '已删除待办',
  'items.dispatch': '已派发待办',
  'tasks.create': '已创建任务',
  'tasks.set_state': '已更新任务',
  'tasks.delete': '已删除任务',
  'employees.hire': '已添加员工',
  'employees.create': '已创建员工',
  'employees.bind_channel_begin': '扫码绑定本岗 AI 员工',
  'employees.bind_channel_apply': '已绑定本岗 AI 员工',
  'agents.create': '已创建 BOT',
  'agents.update': '已更新 BOT',
  'agents.delete': '已删除 BOT',
  'settings.set_default_model': '已更新默认模型',
  'appearance.patch': '已更新外观',
  'skills.install': '已安装技能',
  'automation.create': '已创建定时任务',
  'mcp.set': '已更新 MCP',
}

const READ_VERBS = new Set([
  'list',
  'get',
  'search',
  'catalog',
  'help',
  'notes',
  'note_get',
  'history',
  'sources',
  'scan',
  'timeline',
  'trail',
  'worklog',
  'execution_trail',
  'agents',
])

const TITLE_OVERRIDES: Record<string, (label: string) => string> = {
  'items.create': (label) => `创建「${label}」待办事项成功`,
  'items.update': (label) => `修改「${label}」待办事项成功`,
  'items.delete': (label) => `已删除待办事项「${label}」`,
  'items.dispatch': (label) => `已将「${label}」派发给员工`,
  'tasks.create': (label) => `创建「${label}」协作任务成功`,
  'tasks.set_state': (label) => `协作任务「${label}」状态已更新`,
  'tasks.delete': (label) => `已删除协作任务「${label}」`,
  'employees.hire': (label) => `已添加智能体员工「${label}」`,
  'employees.get': (label) => `员工「${label}」`,
  'employees.brief': (label) => `员工「${label}」近况`,
  'employees.chat_send': (label) => `已向「${label}」发送消息`,
  'employees.messages': (label) => `员工「${label}」近况消息`,
  'employees.list': () => '员工列表',
  'employees.org_status': () => '员工名册',
  'employees.board_overview': () => '员工看板',
  'employees.create': (label) => `已创建智能体员工「${label}」`,
  'employees.bind_channel_begin': (label) => `已为「${label}」生成绑定二维码`,
  'employees.bind_channel_apply': (label) => `已绑定本岗 AI 员工「${label}」`,
  'agents.create': (label) => `已创建 BOT「${label}」`,
  'agents.update': (label) => `已更新 BOT「${label}」配置`,
  'agents.delete': (label) => `已删除 BOT「${label}」`,
  'settings.set_default_model': (label) => `默认模型已改为「${label}」`,
  'appearance.patch': () => '界面外观已更新',
  'skills.install': (label) => `已安装技能「${label}」`,
  'automation.create': (label) => `已创建定时任务「${label}」`,
  'mcp.set': () => 'MCP 配置已更新',
}

function parseJsonObject(raw: unknown): Record<string, unknown> | null {
  if (!raw) return null
  if (typeof raw === 'object' && !Array.isArray(raw)) return raw as Record<string, unknown>
  const text = String(raw || '').trim()
  if (!text) return null
  try {
    const parsed = JSON.parse(text) as unknown
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null
  } catch {
    return null
  }
}

function normalizeBotCtaLabel(label: string, fallback: string): string {
  const raw = String(label || '').trim()
  if (!raw) return fallback
  if (/智能体|员工/.test(raw) && /查看|打开/.test(raw)) {
    if (raw.includes('打开')) return '打开 BOT'
    return '查看 BOT'
  }
  return raw
}

function asString(value: unknown): string {
  return String(value ?? '').trim()
}

function asDict(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {}
}

function asDetails(raw: unknown): PlatformFeedbackDetail[] {
  if (!Array.isArray(raw)) return []
  const out: PlatformFeedbackDetail[] = []
  for (const row of raw) {
    if (!row || typeof row !== 'object') continue
    const label = asString((row as Record<string, unknown>).label)
    const value = asString((row as Record<string, unknown>).value)
    if (label && value) out.push({ label, value })
  }
  return out
}

function asOpenStage(raw: unknown): PlatformFeedbackOpenStage | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined
  const row = raw as Record<string, unknown>
  const kind = asString(row.kind)
  const data =
    row.data && typeof row.data === 'object' && !Array.isArray(row.data)
      ? (row.data as Record<string, unknown>)
      : null
  if (!kind && !data) return undefined
  return {
    kind: kind || undefined,
    title: asString(row.title) || undefined,
    layout: asString(row.layout) || undefined,
    data,
  }
}

function asActions(raw: unknown): PlatformFeedbackAction[] {
  if (!Array.isArray(raw)) return []
  const out: PlatformFeedbackAction[] = []
  for (const row of raw) {
    if (!row || typeof row !== 'object') continue
    const label = asString((row as Record<string, unknown>).label)
    if (!label) continue
    const route = asString((row as Record<string, unknown>).route)
    const openStage = asOpenStage((row as Record<string, unknown>).openStage)
    out.push({
      label,
      route: route || undefined,
      external: (row as Record<string, unknown>).external === true,
      openStage,
      autoOpen: (row as Record<string, unknown>).autoOpen === true,
    })
  }
  return out
}

export type PlatformAutoOpenDiag = {
  opened: boolean
  /** 人类可读原因：opened / no-ui / no-actions / no-autoOpen-openStage / openProgress-failed */
  reason: string
  action?: string
  domain?: string
  entityId?: string
  title?: string
  tabId?: string
  actions: Array<{
    label: string
    autoOpen?: boolean
    kind?: string
    route?: string
    path?: string
  }>
}

/** 诊断 + 打开；V4 / 语音旁路共用。 */
export function tryAutoOpenPlatformProgress(
  ui: PlatformUiFeedback | null | undefined,
  opts?: { ownerSessionKey?: string | null },
): PlatformAutoOpenDiag {
  if (!ui) {
    return { opened: false, reason: 'no-ui', actions: [] }
  }
  const enriched = enrichShellPageOpenStages(ui)
  const actions = (Array.isArray(enriched.actions) ? enriched.actions : []).map((a) => ({
    label: String(a.label || '').trim(),
    autoOpen: a.autoOpen === true,
    kind: a.openStage?.kind,
    route: a.route,
    path: asString(a.openStage?.data?.path) || asString(a.openStage?.data?.route) || undefined,
  }))
  const base = {
    action: asString(enriched.action) || undefined,
    domain: asString(enriched.domain) || undefined,
    entityId: asString(enriched.entityId) || asString(enriched.agentCode) || undefined,
    title: asString(enriched.title) || undefined,
    actions,
  }
  if (!actions.length) {
    return { opened: false, reason: 'no-actions', ...base }
  }
  const hit = enriched.actions?.find((a) => a && a.autoOpen && a.openStage)
  if (!hit?.openStage) {
    return { opened: false, reason: 'no-autoOpen-openStage', ...base }
  }
  // V4 + 旧热路径常各开一次；已展开同一 shell-page 时直接算成功，少一次 store/挂载抖动
  {
    const snap = rightStageStore.getSnapshot()
    const wantKind = normalizeRightStageKind(hit.openStage.kind)
    const cur = snap.surface
    const curKind = normalizeRightStageKind(cur?.kind)
    if (
      wantKind === 'shell-page' &&
      curKind === 'shell-page' &&
      !snap.collapsed &&
      cur
    ) {
      const norm = (p: string) => {
        let s = String(p || '').trim()
        if (s.startsWith('#')) s = s.slice(1)
        if (!s.startsWith('/')) s = `/${s}`
        return s.split('?')[0].replace(/\/+$/, '') || '/'
      }
      const wantPath = norm(
        asString(hit.openStage.data?.path) || asString(hit.openStage.data?.route) || '',
      )
      const curPath = norm(asString(cur.data?.path) || asString(cur.data?.route) || '')
      if (wantPath && curPath && wantPath === curPath) {
        return {
          opened: true,
          reason: 'already-open',
          tabId: snap.activeKey || `shell-page:${cur.id}`,
          ...base,
        }
      }
    }
  }
  logRightStageTrigger('maybeAutoOpenPlatformProgress', {
    kind: hit.openStage?.kind,
    label: hit.label,
    openStage: hit.openStage,
    action: base.action,
    domain: base.domain,
  })
  // 【self-evolution-bot · 2026-12-11 · 第147轮 · 模型:Xing4.1-Preview】
  // 改了什么：归属优先用调用方显式传入的 ownerSessionKey（事件所属会话），
  //   拿不到才回落当前 UI 会话。
  // 为什么（用户实测「会话错乱的」）：切会话那一帧 getCurrentRightStageSessionKey()
  //   还是旧会话 —— 12-11 会话的 platform 事件把 douyin-script-assistant 签
  //   钉到了用户正看的 12-05 会话上，签闪现又消失（web-state 16:54:08 tabs=0）。
  //   ownerSk 错了，isBackgroundOwner 判据跟着错，后台写入直接进了 live 表。
  // 判据：WS 实时通道带事件会话键；tools 列表扫描（无事件上下文）仍钉当前 UI 会话。
  const ownerSk =
    String(opts?.ownerSessionKey || getCurrentRightStageSessionKey() || '').trim()
  const progressKind = normalizeRightStageKind(hit.openStage.kind)
  // 工作流运行类：产品预期是立刻看见实时图；其它 autoOpen 仍尊重用户收起锁
  const forceWorkflowLive =
    progressKind === 'collab-workflow' &&
    (base.action === 'workflow.run' ||
      base.action === 'workflow.resume' ||
      base.action === 'workflow.recover' ||
      base.action === 'workflow.run_status')
  // 【self-evolution-bot · 2026-11-21 · 第104轮 · 模型:deepseek-v4.1-flash-1017】
  // 改了什么：把「用户主动喊某个员工干活」这一类动作也纳入 forceExpand，
  //   视同用户亲手操作——立刻切到那场对话，不再只建签。
  // 为什么（本轮真机实测，用户原话「新打开的也没有显示最新的，也没有进行切换」）：
  //   10:45:50 我 chat_send 给情绪陪伴Bot，10:45:59 上报 tabs=4 且新签已在列，
  //   但 activeKey 三次上报都还是 shell-page:shell:/tasks；直到 10:46:23 才变过去。
  //   根因就是这里：只有 workflow.* 放行 forceExpand，其余 autoOpen 走
  //   expandUnlessUserCollapsed() —— 只展开不切签；而 store.show 的
  //   shouldActivate = forceExpand || !pinAlive，用户钉过任何签就永远不切。
  //   用户刚说完话，最想看的就是对方回应；这不是「系统后台弹窗抢视线」，
  //   是用户自己发起的动作，必须切过去。
  // 判据：调用方由用户发起（chat_send / dispatch / hire / resume / wake / create）
  //   一律 forceExpand；纯后台推送（生图完成、检查点落盘）保持不抢。
  const USER_INITIATED_CHAT_ACTIONS = new Set([
    'employees.chat_send',
    'employees.dispatch',
    'employees.hire',
    'employees.resume',
    'employees.wake',
    'employees.create',
    'items.dispatch',
    'tasks.create',
    'tasks.set_state',
  ])
  const userInitiatedOpen = USER_INITIATED_CHAT_ACTIONS.has(String(base.action || '').trim())
  const forceExpandOpen = forceWorkflowLive || userInitiatedOpen
  const tabId = openProgressFromPanelSet(hit.openStage, {
    sessionKey: ownerSk || undefined,
    forceExpand: forceExpandOpen,
  })
  if (!tabId) {
    logRightStageTrigger('maybeAutoOpenPlatformProgress failed', {
      reason: 'openProgress-failed',
      kind: hit.openStage?.kind,
      dataKeys: hit.openStage?.data ? Object.keys(hit.openStage.data) : [],
    })
    return { opened: false, reason: 'openProgress-failed', tabId: '', ...base }
  }
  if (forceExpandOpen) {
    rightStageStore.expand()
  } else {
    // 用户刚点收起时不要强行撑开（否则收起钮像失灵）。
    rightStageStore.expandUnlessUserCollapsed()
  }
  void import('../xw-voice-mode.js')
    .then((m) => {
      if (!m.isXwVoiceMode?.()) return
      m.allowXwVoiceSummary?.()
      if (forceExpandOpen) rightStageStore.expand()
      else rightStageStore.expandUnlessUserCollapsed()
    })
    .catch(() => {})
  logRightStageTrigger(
    'maybeAutoOpenPlatformProgress opened',
    { tabId, kind: hit.openStage?.kind, label: hit.label, forceWorkflowLive, ...base },
    { store: rightStageStore },
  )
  return { opened: true, reason: 'opened', tabId, ...base }
}

/**
 * 若 CTA 带 autoOpen+openStage，立刻拉开右栏（进度 kind 或 shell-page）。
 * 共享工具：V4（ConversationTurnGroup）与旧 AG-UI 热路径都会调用。
 * 默认产品聊天以 V4 调用为准；只改调用方不够时再改本函数。
 */
export function maybeAutoOpenPlatformProgress(
  ui: PlatformUiFeedback | null | undefined,
  opts?: { ownerSessionKey?: string | null },
): boolean {
  return tryAutoOpenPlatformProgress(ui, opts).opened
}

function pickLabel(obj: Record<string, unknown>, args: Record<string, unknown>): string {
  const item = asDict(obj.item)
  const agent = asDict(obj.agent)
  const skill = asDict(obj.skill)
  return (
    asString(item.title) ||
    asString(item.name) ||
    asString(obj.title) ||
    asString(obj.name) ||
    asString(obj.role_name) ||
    asString(agent.agent_name) ||
    asString(agent.agent_code) ||
    asString(skill.name) ||
    asString(obj.model) ||
    asString(args.title) ||
    asString(args.name) ||
    asString(args.model) ||
    asString(args.agent_code)
  )
}

function pickEntityId(obj: Record<string, unknown>, args: Record<string, unknown>): string {
  const item = asDict(obj.item)
  const agent = asDict(obj.agent)
  return (
    asString(item.id) ||
    asString(obj.item_id) ||
    asString(obj.task_id) ||
    asString(obj.agent_code) ||
    asString(agent.agent_code) ||
    asString(obj.id) ||
    asString(args.item_id) ||
    asString(args.task_id) ||
    asString(args.agent_code)
  )
}

/** Delete/archive/clear: entity is gone — notify only, no 「查看xxx」 CTA. */
function entityRemovedByAction(action: string): boolean {
  const verb = String(action || '').split('.')[1] || ''
  return verb === 'delete' || verb === 'archive' || verb === 'clear' || verb === 'note_delete'
}

function shellPageAction(opts: {
  label: string
  path: string
  mountId: string
  title?: string
  entityLabel?: string
  autoOpen?: boolean
  focusId?: string
  route?: string
}): PlatformFeedbackAction {
  const path = String(opts.path || '').trim()
  // 标签用实体名；title 同时写进 openStage 与 data，防 V4 mirror 丢字段时仍能回落
  const nice =
    String(opts.entityLabel || opts.title || '').trim() ||
    (opts.mountId.startsWith('employees')
      ? 'BOT'
      : opts.mountId.startsWith('items')
        ? '待办'
        : opts.mountId.startsWith('tasks')
          ? '任务'
          : '页面')
  const data: Record<string, unknown> = {
    path,
    route: path,
    mountId: opts.mountId,
    title: nice,
    entityLabel: String(opts.entityLabel || opts.title || '').trim(),
  }
  const focusId = String(opts.focusId || '').trim()
  if (focusId) data.focusId = focusId
  const out: PlatformFeedbackAction = {
    label: opts.label,
    route: String(opts.route || path).trim() || path,
    openStage: {
      kind: 'shell-page',
      title: nice,
      layout: 'wide',
      data,
    },
  }
  if (opts.autoOpen) out.autoOpen = true
  return out
}

/**
 * 是否允许「只读壳页」自动展开右栏。
 *
 * 【self-evolution-bot · 2026-11-20 · 第87轮 · 模型:deepseek-v4.1-flash-1017】
 * 改了什么：从「一长串 if 动作名」改成只认后端同一份闸门（AUTO_OPEN_ACTIONS）。
 * 为什么：用户 2026-11-20 要求「前端跟后端架构不能是混乱的」。原来这里硬编码
 * 16 个动作（含 employees.list / tasks.list / items.get 等纯只读），和后端
 * platform_ui_feedback.py 的白名单各写一份，已经漂移。现在只读动作统一返回 false，
 * 前端不再自行推导「该不该弹」——真正的自动展开判定在后端 CTA 的 autoOpen 字段。
 */
function shouldAutoOpenAction(action: string): boolean {
  const act = String(action || '').trim()
  if (!act) return false
  // 真源优先：后端契约一旦拉到位，就完全按后端给的两张清单判定。
  const contract = getCachedRightPanelContract()
  if (contract && contract.ok) {
    if (contract.readOnlyActions.includes(act)) return false
    return contract.autoOpenActions.includes(act)
  }
  // 契约还没拉到（启动瞬间 / 后端不可达）：退回本地兜底表，语义与后端一致。
  if (READ_ONLY_ACTIONS.has(act)) return false
  return AUTO_OPEN_ACTIONS.has(act)
}

/**
 * 派活 / 叫醒 / 续聊：args 阶段即可挂员工过程（不必等 RESULT）。
 *
 * 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
 * 改了什么：这张表从「独立白名单 + 直接写 autoOpen:true」改为「只声明 eager 时机」，
 * 是否自动展开一律先问 shouldAutoOpenAction()（真源优先），本表不再单独决定开不开。
 * 为什么：它不经过判据就直接 autoOpen:true，是同一文件里第 5 处绕过真源的私有白名单。
 * 当前 4 个动作恰好都在 AUTO_OPEN_ACTIONS 里，所以「看起来对」——
 * 但那是巧合：哪天真源把某个移出自动开，这里照样会弹，且没有任何测试会红。
 * 门禁：test_eager_list_is_subset_of_auto_open（后端对账文件）。
 */
const EAGER_EMPLOYEE_PROCESS_ACTIONS = new Set([
  'employees.wake',
  'employees.dispatch',
  'employees.resume',
  'employees.chat_send',
])

const eagerPlatformAutoOpenedIds = new Set<string>()

function rememberEagerPlatformOpen(toolCallId: string): void {
  if (!toolCallId) return
  eagerPlatformAutoOpenedIds.add(toolCallId)
  if (eagerPlatformAutoOpenedIds.size > 256) {
    const oldest = eagerPlatformAutoOpenedIds.values().next().value
    if (oldest !== undefined) eagerPlatformAutoOpenedIds.delete(oldest)
  }
}

function pickEagerEntityId(args: Record<string, unknown>, domain: string): string {
  return (
    asString(args.agent_code) ||
    asString(args.agentCode) ||
    asString(args.assignee) ||
    asString(args.assigned_to) ||
    asString(args.name) ||
    (domain === 'tasks' ? asString(args.task_id) || asString(args.taskId) : '') ||
    (domain === 'items' ? asString(args.item_id) || asString(args.itemId) || asString(args.id) : '') ||
    asString(args.entity_id) ||
    asString(args.entityId)
  )
}

/**
 * 平台工具 args 一解析出可开栏 action，立刻拉开右栏（不必等 TOOL_CALL_RESULT）。
 * 解决：employees.list / hire / wake 等要等结果才弹，用户感觉「调了很多次才出来」。
 */
export function tryEagerAutoOpenPlatformFromArgs(
  argsText: string | null | undefined,
  opts?: { toolCallId?: string; toolName?: string },
): PlatformAutoOpenDiag {
  const empty: PlatformAutoOpenDiag = { opened: false, reason: 'no-args', actions: [] }
  const toolName = asString(opts?.toolName).toLowerCase()
  if (toolName && toolName !== 'platform') {
    return { ...empty, reason: 'not-platform' }
  }
  const toolCallId = asString(opts?.toolCallId)
  if (toolCallId && eagerPlatformAutoOpenedIds.has(toolCallId)) {
    return { ...empty, reason: 'already-eager', action: undefined }
  }
  const args = parseJsonObject(argsText)
  if (!args) return empty
  const action = asString(args.action)
  if (!action.includes('.')) return { ...empty, reason: 'no-action' }
  const domain = action.split('.', 1)[0] || ''
  const entityId = pickEagerEntityId(args, domain)
  const entityLabel =
    asString(args.role_name) ||
    asString(args.roleName) ||
    asString(args.title) ||
    asString(args.name) ||
    entityId

  let ui: PlatformUiFeedback | null = null
  // 真源兜底：本表只声明「args 阶段就能挂过程」，开不开一律由 shouldAutoOpenAction 定。
  if (EAGER_EMPLOYEE_PROCESS_ACTIONS.has(action) && entityId && shouldAutoOpenAction(action)) {
    const taskId =
      asString(args.task_id) || asString(args.taskId) || asString(args.related_task_id) || `live:${entityId}`
    const sessionKey = asString(args.session_key) || asString(args.sessionKey)
    ui = {
      kind: 'success',
      action,
      domain: 'employees',
      entityId,
      agentCode: entityId,
      entityLabel: entityLabel || entityId,
      title: entityLabel || entityId,
      actions: [
        {
          label: action === 'employees.chat_send' ? '打开对话' : '查看进度',
          autoOpen: true,
          openStage: {
            kind: 'employeeProcess',
            title: entityLabel || entityId,
            layout: 'wide',
            data: {
              taskId,
              agentCode: entityId,
              busy: true,
              roleName: entityLabel || undefined,
              ...(sessionKey ? { sessionKey } : {}),
            },
          },
        },
      ],
    }
  } else if (shouldAutoOpenAction(action)) {
    // actions 留空：enrichShellPageOpenStages 按 action 补 shell-page + autoOpen
    ui = {
      kind: 'success',
      action,
      domain,
      entityId: entityId || null,
      agentCode: domain === 'employees' ? entityId || undefined : undefined,
      entityLabel: entityLabel || undefined,
      title: TITLE_OVERRIDES[action]?.(entityLabel || entityId || domain) || '平台操作',
      actions: [],
    }
  } else {
    return { ...empty, reason: 'not-eager-action', action, domain }
  }

  const diag = tryAutoOpenPlatformProgress(ui)
  if (diag.opened && toolCallId) rememberEagerPlatformOpen(toolCallId)
  if (diag.opened) {
    logRightStageTrigger('eagerAutoOpenPlatformFromArgs', {
      toolCallId: toolCallId || null,
      action,
      domain,
      entityId: entityId || null,
      tabId: diag.tabId,
    })
  }
  return diag
}

function isProgressOpenStageKind(kind: string | null | undefined): boolean {
  const k = String(kind || '').trim()
  return (
    k === 'employeeProcess' ||
    k === 'employee-process' ||
    k === 'collab-workflow' ||
    k === 'collab_workflow' ||
    k === 'collabSubtaskTranscript' ||
    k === 'collab-subtask'
  )
}

/**
 * 把「只有 route」的查看员工/任务 CTA 升成 shell-page openStage。
 * 解决：最新通知（Info Rail）已出，但 V4 display / 旧网关未带 openStage → 更右 Stage 不开。
 */
export function enrichShellPageOpenStages(ui: PlatformUiFeedback): PlatformUiFeedback {
  const action = asString(ui.action)
  const domain = asString(ui.domain)
  const entityId = asString(ui.entityId) || asString(ui.agentCode)
  const entityLabel = asString(ui.entityLabel)
  // 显式标注：map 重塑会把 openStage 变成「必填但可 undefined」，与
  // PlatformFeedbackAction 的可选 openStage 失配，导致后面 actions.push 报 TS2345
  const actions: PlatformFeedbackAction[] = (Array.isArray(ui.actions) ? ui.actions : []).map((a) => ({
    ...a,
    openStage: a.openStage ? { ...a.openStage, data: a.openStage.data ? { ...a.openStage.data } : a.openStage.data } : undefined,
  }))
  const hasProgressStage = actions.some((a) => isProgressOpenStageKind(a.openStage?.kind))
  const autoOk = shouldAutoOpenAction(action) && !hasProgressStage

  let touched = false
  for (const a of actions) {
    const route = asString(a.route)
    const existingKind = asString(a.openStage?.kind)
    if (existingKind === 'shell-page' || existingKind === 'shell_page' || existingKind === 'shellPage') {
      if (autoOk && !a.autoOpen) {
        a.autoOpen = true
        touched = true
      }
      // 旧 CTA 可能写 /employees → 归一成 /proactive，否则挂载表 miss
      if (a.openStage) {
        const rawPath = asString(a.openStage.data?.path) || asString(a.openStage.data?.route) || asString(a.route)
        let nextPath = rawPath
        if (
          rawPath === '/employees' ||
          rawPath === '/employees/' ||
          rawPath === '/agents' ||
          rawPath === '/agents/'
        ) {
          nextPath = '/proactive'
        } else {
          const m = rawPath.match(/^\/(?:employees|agents)\/([^/?#]+)\/?$/)
          if (m) nextPath = `/proactive/${decodeURIComponent(m[1])}`
        }
        if (nextPath && nextPath !== rawPath) {
          a.openStage = {
            ...a.openStage,
            data: {
              ...(a.openStage.data || {}),
              path: nextPath,
              route: nextPath,
            },
          }
          a.route = nextPath
          touched = true
        }
      }
      // 旧文案「查看智能体」→「查看 BOT」
      if (a.label) {
        const nextLabel = normalizeBotCtaLabel(a.label, a.label)
        if (nextLabel !== a.label) {
          a.label = nextLabel
          touched = true
        }
      }
      // 已有 shell-page 但标题是 path / 空：用 entityLabel 补可读名
      if (entityLabel && a.openStage) {
        const cur = asString(a.openStage.title) || asString(a.openStage.data?.title)
        if (!cur || cur.startsWith('/') || cur.startsWith('#/')) {
          a.openStage = {
            ...a.openStage,
            title: entityLabel,
            data: {
              ...(a.openStage.data || {}),
              title: entityLabel,
              entityLabel,
            },
          }
          touched = true
        }
      }
      continue
    }
    if (existingKind) continue

    if (
      route === '/proactive' ||
      route === '/proactive/' ||
      route === '/employees' ||
      route === '/employees/' ||
      route === '/agents' ||
      route === '/agents/'
    ) {
      Object.assign(
        a,
        shellPageAction({
          label: normalizeBotCtaLabel(a.label || '', '打开 BOT'),
          path: '/proactive',
          mountId: 'employees.board',
          title: 'BOT',
          entityLabel: 'BOT',
          autoOpen: autoOk,
        }),
      )
      touched = true
      continue
    }
    const emp = route.match(/^\/(?:proactive|employees|agents)\/([^/?#]+)\/?$/)
    if (emp && emp[1] !== 'board' && emp[1] !== 'approvals') {
      const path = `/proactive/${decodeURIComponent(emp[1])}`
      Object.assign(
        a,
        shellPageAction({
          label: normalizeBotCtaLabel(a.label || '', '查看 BOT'),
          path,
          mountId: 'employees.detail',
          title: entityLabel || 'BOT',
          entityLabel: entityLabel || undefined,
          autoOpen: autoOk,
        }),
      )
      touched = true
      continue
    }
    const task = route.match(/^\/task\/([^/?#]+)\/?$/)
    if (task) {
      const path = `/task/${decodeURIComponent(task[1])}`
      Object.assign(
        a,
        shellPageAction({
          label: a.label || '查看任务',
          path,
          mountId: 'tasks.detail',
          title: entityLabel || '任务',
          entityLabel: entityLabel || undefined,
          // 有进度 CTA 时不抢栏；无进度时 tasks.create 也可开详情
          autoOpen: autoOk,
        }),
      )
      touched = true
      continue
    }
    // 主区待办深链 / 旧 route → 右栏 items.board
    if (
      route === '/tasks' ||
      route === '/tasks/' ||
      route.startsWith('/tasks?') ||
      route === '/tasks/items' ||
      route.startsWith('/tasks/items')
    ) {
      const qs = route.includes('?') ? route.slice(route.indexOf('?') + 1) : ''
      const params = new URLSearchParams(qs)
      const tab = params.get('tab') || ''
      const focus = params.get('focus') || entityId || ''
      const asItems =
        tab === 'items' ||
        route === '/tasks/items' ||
        route.startsWith('/tasks/items') ||
        domain === 'items' ||
        action.startsWith('items.')
      if (asItems) {
        Object.assign(
          a,
          shellPageAction({
            label: a.label || '打开待办',
            path: '/tasks/items',
            mountId: 'items.board',
            title: entityLabel || '待办',
            entityLabel: entityLabel || '待办',
            focusId: focus || undefined,
            route: focus ? `/tasks?tab=items&focus=${encodeURIComponent(focus)}` : '/tasks?tab=items',
            // 【self-evolution-bot · 2026-11-20 · 第87轮 · 模型:deepseek-v4.1-flash-1017】
            // 改了什么：删掉 `autoOk || action === 'items.list' | 'items.create' | 'items.update'
            // | 'items.get'` 这条硬编码 OR。
            // 为什么：这 4 个动作一条都不在 AUTO_OPEN_ACTIONS 里（后端真源
            // should_auto_open 也全返 False），硬编码 OR 把统一判据整个绕过了——
            // 用户「只读查询也自动弹右栏、莫名其妙打开」就是这么来的。现在一律听 autoOk。
          }),
        )
      } else {
        Object.assign(
          a,
          shellPageAction({
            label: a.label || '打开任务',
            path: '/tasks',
            mountId: 'tasks.board',
            title: '任务',
            entityLabel: '任务',
            route: '/tasks',
            // 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
            // 改了什么：删掉 `|| action === 'tasks.list'`。
            // 为什么：tasks.list 是 READ_ONLY_ACTIONS 成员，这一条让「列一下任务」也撑开
            // 右栏，与后端 should_auto_open 直接矛盾。同型绕过本文件已发现 3 处，全部只认 autoOk。
            autoOpen: autoOk,
          }),
        )
      }
      touched = true
    }
  }

  if (
    autoOk &&
    entityId &&
    (domain === 'employees' || action.startsWith('employees.')) &&
    action !== 'employees.list' &&
    action !== 'employees.org_status' &&
    action !== 'employees.board_overview' &&
    !actions.some((a) => String(a.openStage?.kind || '').includes('shell'))
  ) {
    actions.push(
      shellPageAction({
        label: '查看 BOT',
        path: `/proactive/${entityId}`,
        mountId: 'employees.detail',
        title: entityLabel || 'BOT',
        entityLabel: entityLabel || undefined,
        autoOpen: true,
      }),
    )
    touched = true
  }

  if (
    (action === 'employees.list' ||
      action === 'employees.org_status' ||
      action === 'employees.board_overview') &&
    !actions.some((a) => String(a.openStage?.kind || '').includes('shell'))
  ) {
    actions.push(
      shellPageAction({
        label: '打开 BOT',
        path: '/proactive',
        mountId: 'employees.board',
        title: 'BOT',
        entityLabel: 'BOT',
        autoOpen: autoOk,
      }),
    )
    touched = true
  }

  if (
    (action === 'tasks.list' || (domain === 'tasks' && action === 'tasks.list')) &&
    !actions.some((a) => String(a.openStage?.kind || '').includes('shell'))
  ) {
    actions.push(
      shellPageAction({
        label: '打开任务',
        path: '/tasks',
        mountId: 'tasks.board',
        title: '任务',
        entityLabel: '任务',
        autoOpen: autoOk,
      }),
    )
    touched = true
  }

  if (
    (action === 'items.list' ||
      action === 'items.create' ||
      action === 'items.update' ||
      action === 'items.get') &&
    !actions.some((a) => String(a.openStage?.kind || '').includes('shell'))
  ) {
    actions.push(
      shellPageAction({
        label: action === 'items.list' ? '打开待办' : '查看事项',
        path: '/tasks/items',
        mountId: 'items.board',
        title: entityLabel || '待办',
        entityLabel: entityLabel || '待办',
        focusId: entityId || undefined,
        route: entityId
          ? `/tasks?tab=items&focus=${encodeURIComponent(entityId)}`
          : '/tasks?tab=items',
        autoOpen: autoOk,
      }),
    )
    touched = true
  }

  // workflow.run：旧 CTA route=/apps 升成右栏本次运行（勿整窗跳工作流菜单）
  if (domain === 'workflow' || action.startsWith('workflow.')) {
    const progressSibling = actions.find((a) => isProgressOpenStageKind(a.openStage?.kind))
    const siblingTid =
      asString(progressSibling?.openStage?.data?.mainTaskId) ||
      asString(progressSibling?.openStage?.data?.main_task_id) ||
      asString(progressSibling?.openStage?.data?.taskId) ||
      asString(progressSibling?.openStage?.data?.task_id)
    const tid = siblingTid || entityId
    for (const a of actions) {
      // 已有 collab-workflow 但丢了 mainTaskId：用 entityId 补上（否则点 CTA 没反应）
      if (isProgressOpenStageKind(a.openStage?.kind)) {
        const existing =
          asString(a.openStage?.data?.mainTaskId) ||
          asString(a.openStage?.data?.main_task_id) ||
          asString(a.openStage?.data?.taskId) ||
          asString(a.openStage?.data?.task_id)
        if (!existing && tid && a.openStage) {
          a.openStage = {
            ...a.openStage,
            data: { ...(a.openStage.data || {}), mainTaskId: tid },
          }
          touched = true
        }
        continue
      }
      const route = asString(a.route)
      const isAppsList = route === '/apps' || route === '/apps/'
      const isAppsRun = /^\/apps\/[^/?#]+\/run(?:\?|$)/.test(route)
      if (!isAppsList && !isAppsRun) continue
      if (!tid) {
        // 没有 task id：去掉假菜单链，避免点了跳 /apps
        a.route = undefined
        touched = true
        continue
      }
      a.label = a.label || '打开工作流'
      // 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
      // 改了什么：删掉 `|| action === 'workflow.run'`。
      // 为什么：workflow.run 已在 AUTO_OPEN_ACTIONS 里，autoOk 已经会为真；
      // 单写一条只会让「autoOk 为假」的情况下（例如它被移出白名单）仍然强开，属绕过判据。
      a.autoOpen = a.autoOpen === true || autoOk
      a.openStage = {
        kind: 'collab-workflow',
        data: { mainTaskId: tid },
      }
      // 保留深链仅作挂载失败回落；列表菜单不再回落
      if (isAppsList) a.route = undefined
      touched = true
    }
    if (
      tid &&
      (action === 'workflow.run' ||
        action === 'workflow.resume' ||
        action === 'workflow.recover' ||
        action === 'workflow.run_status') &&
      !actions.some((a) => isProgressOpenStageKind(a.openStage?.kind))
    ) {
      actions.unshift({
        label: '打开工作流',
        // 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
        // 改了什么：`autoOpen: true` → `autoOpen: autoOk`。
        // 为什么：这一支包含 workflow.run_status（read，只在 READ_ONLY_ACTIONS），
        // 原来无条件 true，等于「查个运行状态也撑开右栏」。workflow.run/resume/recover
        // 已在白名单里，autoOk 自然为真，行为不变。
        autoOpen: autoOk,
        openStage: { kind: 'collab-workflow', data: { mainTaskId: tid } },
      })
      touched = true
    }
  }

  if (!touched) return ui
  return { ...ui, actions }
}

function buildActions(action: string, domain: string, entityId: string): PlatformFeedbackAction[] {
  if (entityRemovedByAction(action)) return []

  if (domain === 'items' && (action === 'items.list' || !entityId)) {
    return [
      shellPageAction({
        label: '打开待办',
        path: '/tasks/items',
        mountId: 'items.board',
        title: '待办',
        entityLabel: '待办',
        route: '/tasks?tab=items',
        autoOpen: shouldAutoOpenAction(action),
      }),
    ]
  }
  if (domain === 'items' && entityId) {
    return [
      shellPageAction({
        label: '查看事项',
        path: '/tasks/items',
        mountId: 'items.board',
        title: '待办',
        focusId: entityId,
        route: `/tasks?tab=items&focus=${encodeURIComponent(entityId)}`,
        autoOpen: shouldAutoOpenAction(action),
      }),
    ]
  }
  if (domain === 'tasks' && action === 'tasks.list') {
    return [
      shellPageAction({
        label: '打开任务',
        path: '/tasks',
        mountId: 'tasks.board',
        title: '任务',
        entityLabel: '任务',
        autoOpen: shouldAutoOpenAction(action),
      }),
    ]
  }
  if (domain === 'tasks' && entityId) {
    return [
      shellPageAction({
        label: '查看任务',
        path: `/task/${entityId}`,
        mountId: 'tasks.detail',
        autoOpen: shouldAutoOpenAction(action),
      }),
    ]
  }
  if (
    domain === 'employees' &&
    (action === 'employees.list' ||
      action === 'employees.org_status' ||
      action === 'employees.board_overview')
  ) {
    return [
      shellPageAction({
        label: '打开 BOT',
        path: '/proactive',
        mountId: 'employees.board',
        title: 'BOT',
        entityLabel: 'BOT',
        autoOpen: shouldAutoOpenAction(action),
      }),
    ]
  }
  if (domain === 'employees' && entityId) {
    return [
      shellPageAction({
        label: '查看 BOT',
        path: `/proactive/${entityId}`,
        mountId: 'employees.detail',
        autoOpen: shouldAutoOpenAction(action),
      }),
    ]
  }
  // agents.* 与 employees.* 同一产品概念（BOT）；勿再跳退役的 /agents 页
  if (domain === 'agents' && entityId) {
    return [
      shellPageAction({
        label: '查看 BOT',
        path: `/proactive/${entityId}`,
        mountId: 'employees.detail',
        autoOpen: shouldAutoOpenAction(action),
      }),
    ]
  }
  if (domain === 'agents') {
    return [
      shellPageAction({
        label: '打开 BOT',
        path: '/proactive',
        mountId: 'employees.board',
        title: 'BOT',
        entityLabel: 'BOT',
        autoOpen: shouldAutoOpenAction(action),
      }),
    ]
  }
  if (domain === 'skills') {
    return [{ label: '打开技能', route: '/settings?tab=skill-management' }]
  }
  if (domain === 'mcp') {
    return [{ label: '打开 MCP', route: '/settings?tab=mcp-connectors' }]
  }
  if (domain === 'automation') {
    return [{ label: '打开自动化', route: '/automation' }]
  }
  if (domain === 'settings') {
    return [{ label: '打开设置', route: action.includes('model') ? '/models' : '/settings' }]
  }
  if (domain === 'knowledge') {
    return [{ label: '打开知识库', route: '/knowledge' }]
  }
  return []
}

function inferPlatformUiFeedbackFallback(
  obj: Record<string, unknown>,
  argsText?: string,
): PlatformUiFeedback | null {
  const action = asString(obj.action)
  if (!action || !action.includes('.')) return null
  const [domain, verb] = action.split('.', 2)
  // ui.*（panel/show/hide/…）全是界面操控，不要冒「ui操作成功」toast / 反馈卡
  if (domain === 'ui') return null
  // openai.chat / vision：结果在工具正文，不要冒「OpenAI…操作成功」
  if (domain === 'openai') return null
  // 普通只读不发反馈；查看详情 / 列表要能开 shell-page
  if (
    !domain ||
    !verb ||
    (READ_VERBS.has(verb) &&
      action !== 'employees.get' &&
      action !== 'employees.brief' &&
      action !== 'employees.list' &&
      action !== 'employees.org_status' &&
      action !== 'employees.board_overview' &&
      action !== 'tasks.get' &&
      action !== 'tasks.list' &&
      action !== 'items.get' &&
      action !== 'items.list')
  ) {
    return null
  }

  const args = parseJsonObject(argsText) || {}
  const label = pickLabel(obj, args) || DOMAIN_ENTITY_ZH[domain] || domain
  const entityId = pickEntityId(obj, args)
  const override = TITLE_OVERRIDES[action]
  const title = override ? override(label) : `${DOMAIN_ENTITY_ZH[domain] || domain}操作成功`
  const destructive = verb === 'delete' || verb === 'archive' || verb === 'clear' || verb === 'note_delete'

  const out: PlatformUiFeedback = {
    kind: destructive ? 'warning' : 'success',
    verb,
    domain,
    entityType: domain,
    entityLabel: label,
    entityId: entityId || null,
    title,
    subtitle:
      domain === 'items'
        ? '已记入任务中心 · 我的事项'
        : domain === 'tasks'
          ? '已记入任务中心 · 协作任务'
          : undefined,
    details: [],
    actions: buildActions(action, domain, entityId),
    action,
  }
  // 绑渠道：无 ui 块时仍从顶层 qr_url 恢复，保证工具下方能出码
  if (action === 'employees.bind_channel_begin') {
    const qrUrl = asString(obj.qr_url || obj.qrUrl)
    const sessionId = asString(obj.session_id || obj.sessionId)
    const channel = asString(obj.channel || args.channel).toLowerCase()
    if (qrUrl) out.qrUrl = qrUrl
    if (sessionId) out.sessionId = sessionId
    if (channel) out.channel = channel
    if (entityId) out.agentCode = entityId
    if (qrUrl || sessionId) out.bindStatus = 'pending'
  }
  return out
}

function uiFromBackend(obj: Record<string, unknown>): PlatformUiFeedback | null {
  const uiRaw = obj.ui
  if (!uiRaw || typeof uiRaw !== 'object' || Array.isArray(uiRaw)) return null
  const ui = uiRaw as Record<string, unknown>
  let title = asString(ui.title)
  if (!title) return null
  const kindRaw = asString(ui.kind).toLowerCase()
  const kind: PlatformUiFeedback['kind'] =
    kindRaw === 'warning' || kindRaw === 'error' ? kindRaw : 'success'
  const action = asString(ui.action || obj.action) || undefined
  const domain = asString(ui.domain) || (action?.includes('.') ? action.split('.')[0] : undefined)
  const entityId = asString(ui.entityId) || asString(ui.agentCode) || asString(obj.agent_code) || null
  let actions = asActions(ui.actions)
  // 线上下发的 ui 偶发只有 title、actions 被 slim 丢光：按 action/domain 回补壳页 CTA
  if (!actions.length && action && domain) {
    actions = buildActions(action, domain, entityId || '')
  }
  let subtitle = asString(ui.subtitle) || undefined
  let entityLabel = asString(ui.entityLabel) || undefined
  // agents/employees 已统一为 BOT：纠正线上下发的旧标题/副标题/CTA 文案
  if (domain === 'agents' || domain === 'employees') {
    const fixBotCopy = (s: string) =>
      String(s || '')
        .replace(/智能体员工/g, 'BOT')
        .replace(/智能体角色/g, 'BOT')
        .replace(/智能体/g, 'BOT')
    title = fixBotCopy(title)
    if (subtitle) subtitle = fixBotCopy(subtitle)
    if (entityLabel) entityLabel = fixBotCopy(entityLabel)
  }
  const out: PlatformUiFeedback = {
    kind,
    verb: asString(ui.verb) || undefined,
    domain: domain || undefined,
    entityType: asString(ui.entityType) || undefined,
    entityLabel,
    entityId,
    icon: asString(ui.icon) || undefined,
    title,
    subtitle,
    details: asDetails(ui.details),
    actions,
    action,
  }
  const qrUrl = asString(ui.qrUrl || ui.qr_url || obj.qr_url || obj.qrUrl)
  const sessionId = asString(ui.sessionId || ui.session_id || obj.session_id || obj.sessionId)
  const channel = asString(ui.channel || obj.channel).toLowerCase()
  const agentCode = asString(ui.agentCode || ui.agent_code || obj.agent_code || obj.agentCode || ui.entityId)
  const bindRaw = asString(ui.bindStatus || ui.bind_status).toLowerCase()
  if (qrUrl) out.qrUrl = qrUrl
  if (sessionId) out.sessionId = sessionId
  if (channel) out.channel = channel
  if (agentCode) out.agentCode = agentCode
  if (
    bindRaw === 'pending' ||
    bindRaw === 'scanning' ||
    bindRaw === 'bound' ||
    bindRaw === 'failed' ||
    bindRaw === 'expired'
  ) {
    out.bindStatus = bindRaw
  } else if (qrUrl && sessionId) {
    out.bindStatus = 'pending'
  }
  return out
}

export function parsePlatformUiFeedback(raw: unknown, argsText?: string): PlatformUiFeedback | null {
  const obj = parseJsonObject(raw)
  if (!obj || obj.ok === false || obj.pending_confirm === true) return null
  const ui = uiFromBackend(obj) || inferPlatformUiFeedbackFallback(obj, argsText)
  return ui ? enrichShellPageOpenStages(ui) : null
}

export function platformFeedbackTitleFromToolOutput(raw: unknown, argsText?: string): string {
  return parsePlatformUiFeedback(raw, argsText)?.title || ''
}

export function navigatePlatformFeedbackRoute(route: string): void {
  let next = asString(route)
  if (!next || typeof window === 'undefined') return
  // 别名落到真实菜单路由，避免主区 404 / 空白 / 错页（旧 CTA 曾把技能指到资源市场）
  const bare = next.replace(/^#/, '').split('?')[0]
  if (
    next === '/employees' ||
    next === '#/employees' ||
    next === '/agents' ||
    next === '#/agents'
  ) {
    next = '/proactive'
  } else if (next === '/tasks/items' || next === '#/tasks/items') next = '/tasks?tab=items'
  else if (bare === '/skills' || bare === '/skills/') {
    // `/skills` → AssetCenter 技能/市场；技能管理在设置中心
    next = '/settings?tab=skill-management'
  } else if (bare === '/tools' || bare === '/tools/') {
    next = '/settings?tab=mcp-connectors'
  } else {
    // agents / employees 已统一为 BOT → /proactive；勿再进退役 #/agents/:code
    const emp = next.replace(/^#/, '').match(/^\/(?:employees|agents)\/([^/?#]+)/)
    if (emp) next = `/proactive/${emp[1]}`
    else {
      const items = next.replace(/^#/, '').match(/^\/tasks\/items\/?(\?.*)?$/)
      if (items) next = `/tasks?tab=items${items[1] || ''}`
    }
  }
  const hash = next.startsWith('#') ? next.slice(1) : next.startsWith('/') ? next : `/${next}`
  window.location.hash = hash
}

/** 平台反馈 CTA：优先 openStage（右栏），失败再跳 route。 */
export function activatePlatformFeedbackAction(
  action: PlatformFeedbackAction | null | undefined,
  ctx?: {
    domain?: string
    action?: string
    entityId?: string | null
    entityLabel?: string
    title?: string
  },
): boolean {
  if (!action) return false
  // 一律走 enrich：旧 /apps 升成 collab-workflow；仅有 entityId 时也能补 openStage
  const enriched = enrichShellPageOpenStages({
    kind: 'success',
    title: ctx?.title || action.label || '查看',
    domain: ctx?.domain,
    action: ctx?.action,
    entityId: ctx?.entityId,
    entityLabel: ctx?.entityLabel,
    actions: [{ ...action }],
  })
  const resolved = enriched.actions?.[0] || action
  const openStage = resolved.openStage
  if (openStage) {
    // 用户点 CTA：必须 forceExpand，否则收起锁会让「打开工作流」像没反应
    const ownerSk = String(getCurrentRightStageSessionKey() || '').trim()
    const tabId = openProgressFromPanelSet(openStage, {
      sessionKey: ownerSk || undefined,
      forceExpand: true,
    })
    if (tabId) return true
  }
  const route = asString(resolved.route || action.route)
  if (route) {
    // 工作流列表菜单：右栏打不开时也不整窗跳 /apps（用户要的是本次运行）
    if (
      (route === '/apps' || route === '/apps/') &&
      (asString(ctx?.domain) === 'workflow' || asString(ctx?.action).startsWith('workflow.'))
    ) {
      return false
    }
    navigatePlatformFeedbackRoute(route)
    return true
  }
  return false
}

export function platformDomainLabel(domain?: string): string {
  const key = String(domain || '').trim()
  return DOMAIN_ENTITY_ZH[key] || key || '平台'
}

export function platformDomainShortLabel(domain?: string): string {
  const key = String(domain || '').trim()
  return DOMAIN_SHORT_ZH[key] || DOMAIN_ENTITY_ZH[key] || key || '平台'
}

/** 消息流 Action Result：短标题 */
export function platformActionCardTitle(ui: PlatformUiFeedback): string {
  const action = String(ui.action || '').trim()
  if (action && CARD_TITLE_OVERRIDES[action]) return CARD_TITLE_OVERRIDES[action]
  const verb = String(ui.verb || '').trim()
  const domain = String(ui.domain || '').trim()
  const shortDomain = platformDomainShortLabel(domain)
  if (verb === 'create') return `已创建${shortDomain}`
  if (verb === 'update' || verb === 'set_state' || verb === 'patch') return `已更新${shortDomain}`
  if (verb === 'delete' || verb === 'archive') return `已删除${shortDomain}`
  const title = String(ui.title || '').trim()
  if (title) {
    // 压缩「创建「xxx」待办事项成功」→ 尽量取前段
    const m = title.match(/^(已?[创修改删除派发更新安装添加]+[^「]*)/)
    if (m?.[1] && m[1].length <= 12) return m[1].replace(/成功$/, '') || title
    if (title.length <= 16) return title.replace(/成功$/, '') || title
  }
  return title || '操作成功'
}

/** 消息流 Action Result：元信息「待办 · UI / Theme · 刚刚」 */
export function platformActionCardMeta(
  ui: PlatformUiFeedback,
  opts?: { appliedAt?: number | null },
): string {
  const parts: string[] = []
  parts.push(platformDomainShortLabel(ui.domain))
  const label = String(ui.entityLabel || '').trim()
  if (label && label !== parts[0]) parts.push(label)
  else if (ui.subtitle) {
    const sub = String(ui.subtitle).trim()
    if (sub) parts.push(sub)
  }
  const at = opts?.appliedAt
  if (at != null && Number.isFinite(Number(at)) && Number(at) > 0) {
    parts.push(formatRelativeJustNow(Number(at)))
  } else {
    parts.push('刚刚')
  }
  return parts.filter(Boolean).join(' · ')
}

function formatRelativeJustNow(ts: number): string {
  const diff = Date.now() - ts
  if (!Number.isFinite(diff) || diff < 60_000) return '刚刚'
  if (diff < 3600_000) return `${Math.floor(diff / 60_000)} 分钟前`
  if (diff < 86400_000) return `${Math.floor(diff / 3600_000)} 小时前`
  return `${Math.floor(diff / 86400_000)} 天前`
}

/** 从 tool 行解析平台 UI（供消息流卡片） */
export function parsePlatformUiFeedbackFromTool(
  tool: Record<string, unknown>,
): PlatformUiFeedback | null {
  if (toolPlatformName(tool) !== 'platform') return null
  if (toolIsRunning(tool)) return null
  return parsePlatformUiFeedback(toolPlatformOutput(tool), toolPlatformArgs(tool))
}

/** 消息流 Action Result 卡片：已完成且带 ui 的 platform 工具行 */
export function collectPlatformResultTools(
  tools: unknown[],
  filterIds?: readonly string[] | null,
): Record<string, unknown>[] {
  if (!Array.isArray(tools) || !tools.length) return []
  const want = filterIds?.length
    ? new Set(filterIds.map((id) => String(id || '').trim()).filter(Boolean))
    : null
  const out: Record<string, unknown>[] = []
  const seen = new Set<string>()
  for (const raw of tools) {
    if (!raw || typeof raw !== 'object') continue
    const row = raw as Record<string, unknown>
    if (toolPlatformName(row) !== 'platform') continue
    const id = String(row.tool_call_id ?? row.id ?? '').trim()
    if (want) {
      if (!id || !want.has(id)) continue
    }
    if (toolIsRunning(row)) continue
    if (!parsePlatformUiFeedbackFromTool(row)) continue
    const dedupe = id || `anon:${out.length}`
    if (seen.has(dedupe)) continue
    seen.add(dedupe)
    out.push(row)
  }
  return out
}

export function platformUiToRunEntry(ui: PlatformUiFeedback, toolCallId?: string): PlatformRunEntry {
  return {
    ...ui,
    id: toolCallId ? `platform:${toolCallId}` : `platform:${ui.action || 'op'}:${ui.entityId || ui.title}:${Date.now()}`,
    toolCallId: toolCallId || undefined,
    appliedAt: Date.now(),
  }
}

/**
 * Live RESULT / tools-scan store bare toolCallId; chat_artifacts may only have
 * ``platform:<toolCallId>``. Check / mark both so a later scan cannot treat the
 * same op as fresh and re-toast / re-open the summary bubble.
 */
export function platformFeedbackSeenKeys(...ids: Array<string | null | undefined>): string[] {
  const out: string[] = []
  const push = (raw: string) => {
    const s = String(raw || '').trim()
    if (!s || out.includes(s)) return
    out.push(s)
    if (s.startsWith('platform:')) {
      const bare = s.slice('platform:'.length).trim()
      if (bare && !out.includes(bare)) out.push(bare)
    } else {
      const prefixed = `platform:${s}`
      if (!out.includes(prefixed)) out.push(prefixed)
    }
  }
  for (const id of ids) push(String(id || ''))
  return out
}

export function hasPlatformFeedbackSeen(
  seen: Set<string>,
  ...ids: Array<string | null | undefined>
): boolean {
  for (const key of platformFeedbackSeenKeys(...ids)) {
    if (seen.has(key)) return true
  }
  return false
}

export function markPlatformFeedbackSeen(
  seen: Set<string>,
  ...ids: Array<string | null | undefined>
): void {
  for (const key of platformFeedbackSeenKeys(...ids)) seen.add(key)
}

export function mergePlatformRunEntries(
  existing: PlatformRunEntry[],
  entry: PlatformRunEntry,
): PlatformRunEntry[] {
  const map = new Map<string, PlatformRunEntry>()
  for (const row of existing) map.set(row.id, row)
  map.set(entry.id, entry)
  return Array.from(map.values()).sort((a, b) => b.appliedAt - a.appliedAt)
}

export function latestPlatformRunEntry(entries: PlatformRunEntry[]): PlatformRunEntry | null {
  if (!entries.length) return null
  return entries.reduce((best, row) => (row.appliedAt >= best.appliedAt ? row : best))
}

export function latestPlatformRunEntryId(entries: PlatformRunEntry[]): string {
  return latestPlatformRunEntry(entries)?.id || ''
}

export function normalizePlatformRunEntries(raw: unknown): PlatformRunEntry[] {
  if (!Array.isArray(raw)) return []
  const out: PlatformRunEntry[] = []
  const seen = new Set<string>()
  for (const row of raw) {
    if (!row || typeof row !== 'object') continue
    const o = row as Record<string, unknown>
    const title = asString(o.title)
    if (!title) continue
    const id = asString(o.id) || `platform:${title}:${out.length}`
    if (seen.has(id)) continue
    seen.add(id)
    const kindRaw = asString(o.kind).toLowerCase()
    const kind: PlatformUiFeedback['kind'] =
      kindRaw === 'warning' || kindRaw === 'error' ? kindRaw : 'success'
    out.push({
      id,
      kind,
      title,
      verb: asString(o.verb) || undefined,
      domain: asString(o.domain) || undefined,
      entityType: asString(o.entityType) || undefined,
      entityLabel: asString(o.entityLabel) || undefined,
      entityId: asString(o.entityId) || null,
      subtitle: asString(o.subtitle) || undefined,
      details: asDetails(o.details),
      actions: asActions(o.actions),
      action: asString(o.action) || undefined,
      toolCallId: asString(o.toolCallId) || undefined,
      appliedAt: Number(o.appliedAt) || Date.now(),
    })
  }
  return out.sort((a, b) => b.appliedAt - a.appliedAt)
}

function parseAppliedAt(raw: unknown): number {
  const n = Number(raw)
  if (Number.isFinite(n) && n > 0) return n
  const parsed = Date.parse(String(raw || ''))
  return Number.isFinite(parsed) && parsed > 0 ? parsed : Date.now()
}

type PlatformArtifactWire = {
  id?: string
  type?: string
  name?: string
  label?: string
  url?: string
  createdAt?: string
  updatedAt?: string
  platformAction?: string
  platformDomain?: string
  platformFeedbackKind?: string
  platformSubtitle?: string
  platformEntityId?: string
  platformEntityLabel?: string
  toolCallId?: string
  platformActions?: unknown
  actions?: unknown
}

/** Restore Info Rail platform rows from persisted session artifacts. */
export function platformRunEntryFromChatArtifact(raw: PlatformArtifactWire): PlatformRunEntry | null {
  if (String(raw.type || '').trim().toLowerCase() !== 'platform') return null
  const title = asString(raw.label || raw.name)
  if (!title) return null
  const kindRaw = asString(raw.platformFeedbackKind).toLowerCase()
  const kind: PlatformUiFeedback['kind'] =
    kindRaw === 'warning' || kindRaw === 'error' ? kindRaw : 'success'
  let actions = asActions(raw.platformActions || raw.actions)
  const route = asString(raw.url)
  if (!actions.length && route) {
    actions = [{ label: '查看', route }]
  }
  const appliedAt = parseAppliedAt(raw.updatedAt || raw.createdAt)
  const toolCallId = asString(raw.toolCallId)
  const id =
    asString(raw.id) ||
    (toolCallId ? `platform:${toolCallId}` : `platform:${asString(raw.platformAction) || title}:${appliedAt}`)
  const entityId = asString(raw.platformEntityId) || null
  const entityLabel = asString(raw.platformEntityLabel) || undefined
  const domain = asString(raw.platformDomain) || undefined
  const actionName = asString(raw.platformAction) || undefined
  // 产物归一化若曾剥掉 openStage，用 entityId 再升成右栏 CTA
  if (domain || actionName || entityId) {
    actions = enrichShellPageOpenStages({
      kind,
      title,
      domain,
      action: actionName,
      entityId,
      entityLabel,
      actions,
    }).actions || actions
  }
  return {
    id,
    kind,
    title,
    subtitle: asString(raw.platformSubtitle) || undefined,
    domain,
    action: actionName,
    entityId,
    entityLabel,
    toolCallId: toolCallId || undefined,
    actions: actions.length ? actions : undefined,
    appliedAt,
  }
}

export function platformRunEntriesFromChatArtifacts(raw: unknown): PlatformRunEntry[] {
  const list = Array.isArray(raw) ? raw : raw == null ? [] : [raw]
  const out: PlatformRunEntry[] = []
  const seen = new Set<string>()
  for (const row of list) {
    if (!row || typeof row !== 'object') continue
    const entry = platformRunEntryFromChatArtifact(row as PlatformArtifactWire)
    if (!entry || seen.has(entry.id)) continue
    seen.add(entry.id)
    out.push(entry)
  }
  return out.sort((a, b) => b.appliedAt - a.appliedAt)
}

export function buildPlatformFeedbackSurface(ui: PlatformUiFeedback): Partial<RightStageSurface> {
  const data: PlatformFeedbackSurfaceData = {
    ...ui,
    appliedAt: Date.now(),
  }
  return {
    id: 'primary',
    kind: 'platform-feedback',
    title: '平台操作',
    layout: 'narrow',
    data: data as unknown as Record<string, unknown>,
  }
}

export function applyPlatformFeedbackFromToolResult(
  raw: unknown,
  opts?: {
    argsText?: string
    toolCallId?: string
    existingEntries?: PlatformRunEntry[]
    /** Live tool results only — history scan must not spam roster reloads. */
    notifyEmployeesRoster?: boolean
    /**
     * 是否处理 employees.chat_send 的 client_effect（开右栏 + pendingSend）。
     * 与 roster 解耦：AG-UI 热路径常关 roster，但仍必须同步 chat_send。
     * 缺省跟 notifyEmployeesRoster；显式传 true/false 优先。
     */
    syncEmployeeChatSend?: boolean
    /** Live results only — history scan must not discard unrelated open tabs. */
    closeRemovedEntityStage?: boolean
  },
): { ui: PlatformUiFeedback; entries: PlatformRunEntry[] } | null {
  const t0 = Date.now()
  void syncPanelAppearanceFromToolResult(raw, { argsText: opts?.argsText })
  if (opts?.notifyEmployeesRoster !== false) {
    syncEmployeesRosterFromToolResult(raw, { argsText: opts?.argsText })
  }
  // Live only：历史扫描勿重复 chatSend。与 roster 开关解耦。
  const syncChat =
    opts?.syncEmployeeChatSend !== undefined
      ? opts.syncEmployeeChatSend
      : opts?.notifyEmployeesRoster !== false
  if (syncChat) {
    void syncEmployeeChatSendFromToolResult(raw, { argsText: opts?.argsText })
  }
  const ui = parsePlatformUiFeedback(raw, opts?.argsText)
  const rawPreview =
    typeof raw === 'string'
      ? raw.slice(0, 400)
      : raw && typeof raw === 'object'
        ? safePreviewObj(raw)
        : String(raw ?? '')
  logRightStagePlatform('applyPlatformFeedback', {
    toolCallId: opts?.toolCallId || null,
    live: opts?.notifyEmployeesRoster !== false,
    hasUi: Boolean(ui),
    action: ui?.action || null,
    domain: ui?.domain || null,
    agentCode: ui?.agentCode || null,
    clientEffect:
      (raw && typeof raw === 'object' && !Array.isArray(raw)
        ? String((raw as Record<string, unknown>).client_effect || '')
        : '') || null,
    actionCount: Array.isArray(ui?.actions) ? ui!.actions!.length : 0,
    autoOpenKinds: (ui?.actions || [])
      .filter((a) => a?.autoOpen && a?.openStage?.kind)
      .map((a) => a.openStage!.kind),
    argsPreview: String(opts?.argsText || '').slice(0, 240) || null,
    rawPreview: rawPreview || null,
    ms: Date.now() - t0,
  })
  if (!ui) return null
  // 删除/归档成功：立刻丢掉指向该实体的右栏页签，避免再点开「Role not found」
  if (opts?.closeRemovedEntityStage !== false && entityRemovedByAction(String(ui.action || ''))) {
    const entityId = String(ui.entityId || ui.agentCode || '').trim()
    if (entityId && ui.domain) {
      void import('./close-removed-entity-stage.js')
        .then((m) => {
          m.closeRightStageTabsForRemovedEntity({
            domain: ui.domain,
            entityId,
            agentCode: ui.agentCode || entityId,
          })
        })
        .catch(() => {})
    }
  }
  const entry = platformUiToRunEntry(ui, opts?.toolCallId)
  const entries = mergePlatformRunEntries(opts?.existingEntries || [], entry)
  return { ui, entries }
}

function toolPlatformName(tool: Record<string, unknown>): string {
  const fn = asDict(tool.function)
  return asString(tool.name || tool.tool_kind || fn.name).toLowerCase()
}

function toolPlatformOutput(tool: Record<string, unknown>): string {
  const preservedUi =
    (tool.platform_ui && typeof tool.platform_ui === 'object' && !Array.isArray(tool.platform_ui)
      ? tool.platform_ui
      : null) ||
    (tool.platformUi && typeof tool.platformUi === 'object' && !Array.isArray(tool.platformUi)
      ? tool.platformUi
      : null)
  if (preservedUi) {
    const payload: Record<string, unknown> = {
      ok: tool.platform_ok !== false && tool.platformOk !== false,
      action: tool.platform_action || tool.platformAction,
      item: tool.platform_item || tool.platformItem,
      agent: tool.platform_agent || tool.platformAgent,
      role: tool.platform_role || tool.platformRole,
      ui: preservedUi,
      // Bind QR may also sit on the tool row after slimming.
      qr_url: (preservedUi as Record<string, unknown>).qrUrl || (preservedUi as Record<string, unknown>).qr_url,
      session_id:
        (preservedUi as Record<string, unknown>).sessionId ||
        (preservedUi as Record<string, unknown>).session_id,
      channel: (preservedUi as Record<string, unknown>).channel,
      agent_code:
        (preservedUi as Record<string, unknown>).agentCode ||
        (preservedUi as Record<string, unknown>).agent_code,
    }
    const preservedSettings = tool.platform_settings
    if (
      preservedSettings &&
      typeof preservedSettings === 'object' &&
      !Array.isArray(preservedSettings)
    ) {
      payload.settings = preservedSettings
    }
    const clientEffect = asString(tool.platform_client_effect)
    if (clientEffect) payload.client_effect = clientEffect
    return JSON.stringify(payload)
  }
  const out = tool.output ?? tool.content ?? tool.result
  if (typeof out === 'string') return out
  if (out && typeof out === 'object') {
    try {
      return JSON.stringify(out)
    } catch {
      return ''
    }
  }
  return ''
}

function toolPlatformArgs(tool: Record<string, unknown>): string {
  const fn = asDict(tool.function)
  const raw = tool.input ?? tool.argsText ?? fn.arguments
  return typeof raw === 'string' ? raw : raw && typeof raw === 'object' ? JSON.stringify(raw) : ''
}

function toolIsRunning(tool: Record<string, unknown>): boolean {
  const phase = asString(tool._aguiPhase)
  const status = asString(tool.status).toLowerCase()
  return phase === 'running' || phase === 'args' || status === 'running' || status === 'pending_approval'
}

/** Scan completed platform tool rows; merge into Info Rail「平台」tab only. */
export function syncPlatformFeedbackFromTools(
  tools: unknown[],
  seen: Set<string>,
  opts?: { existingEntries?: PlatformRunEntry[] },
): { shown: PlatformUiFeedback[]; entries: PlatformRunEntry[] } {
  const shown: PlatformUiFeedback[] = []
  let entries = opts?.existingEntries || []
  if (!Array.isArray(tools)) return { shown, entries }

  for (const raw of tools) {
    if (!raw || typeof raw !== 'object') continue
    const tool = raw as Record<string, unknown>
    if (toolPlatformName(tool) !== 'platform') continue
    if (toolIsRunning(tool)) continue

    const toolCallId = asString(tool.id || tool.tool_call_id || tool.toolCallId)
    if (!toolCallId || hasPlatformFeedbackSeen(seen, toolCallId)) continue

    const output = toolPlatformOutput(tool)
    if (!output.trim()) continue

    const argsText = toolPlatformArgs(tool)
    const result = applyPlatformFeedbackFromToolResult(output, {
      argsText,
      toolCallId,
      existingEntries: entries,
      notifyEmployeesRoster: false,
      // chat_send 必须同步；与 roster 解耦（历史扫描也要能开右栏 pending）
      syncEmployeeChatSend: true,
      // 历史扫描只合并 Info Rail，勿因旧删除记录误关当前打开的页签
      closeRemovedEntityStage: false,
    })
    // 无 ui 的 chat_send：sync 已跑；仍标记 seen，避免重复 pending
    if (!result) {
      const effect =
        typeof output === 'string'
          ? (() => {
              try {
                const o = JSON.parse(output)
                return String(o?.client_effect || '').trim()
              } catch {
                return ''
              }
            })()
          : ''
      if (effect === 'employee_chat_send') markPlatformFeedbackSeen(seen, toolCallId)
      continue
    }

    markPlatformFeedbackSeen(seen, toolCallId, result.entries?.[0]?.id)
    shown.push(result.ui)
    entries = result.entries
    // tools 列表扫描也可能是首个见到结果的路径（早于 AG-UI RESULT 发布）；
    // 必须在此 autoOpen，否则 seen 标过后 RESULT 路径会跳过打开。
    maybeAutoOpenPlatformProgress(result.ui)
  }
  return { shown, entries }
}

export const PLATFORM_FEEDBACK_KIND = 'platform-feedback'

export function canOpenPlatformFeedbackFromTool(tool: Record<string, unknown>): boolean {
  if (toolPlatformName(tool) !== 'platform') return false
  if (toolIsRunning(tool)) return false
  return Boolean(parsePlatformUiFeedback(toolPlatformOutput(tool), toolPlatformArgs(tool)))
}

export function openPlatformFeedbackFromTool(
  tool: Record<string, unknown>,
  existingEntries: PlatformRunEntry[] = [],
): { ui: PlatformUiFeedback; entries: PlatformRunEntry[] } | null {
  const toolCallId = asString(tool.id || tool.tool_call_id)
  const ui = parsePlatformUiFeedback(toolPlatformOutput(tool), toolPlatformArgs(tool))
  if (!ui) return null
  const entry = platformUiToRunEntry(ui, toolCallId)
  const entries = mergePlatformRunEntries(existingEntries, entry)
  return { ui, entries }
}
