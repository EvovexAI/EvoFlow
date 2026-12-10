/**
 * 状态面板（对齐 ZCode 形态）
 *
 * 三态：hidden（不渲染） / capsule（右侧气泡） / panel（右侧悬浮卡）。
 * 布局：对话 | 右侧占位（同底色）；视觉：内容多高就多高的悬浮卡，非通栏块。
 * 与专用 Right Stage 互斥。
 * 两区：
 * - 进程：会话 todo_write 待办 + terminal / 子智能体 / 协作子任务
 * - 智能体 / 员工：普通会话为能力卡；员工会话用 EmployeePane（身份 + 提示词/SOUL/职责同框）
 * - 更多：折叠收纳产物 / 平台 / 调试 / 任务（保留旧侧栏能力，不丢功能）
 *
 * 会话 checklist（todo_write）归「进程」tab，不在对话底部侧栏重复展示。
 * 计划确认条仍在输入区上方（PlanExecConfirm）。
 */

import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  Check,
  ChevronRight,
  CircleCheck,
  CircleDashed,
  CircleSlash,
  CircleX,
  Ellipsis,
  Minimize2,
  Pencil,
  RefreshCw,
  TriangleAlert,
  type LucideIcon,
} from 'lucide-react'
import AgentAvatar from './AgentAvatar.js'
import { AgentCapabilityTabs, type AgentCapabilityPatch } from './AgentCapabilityTabs.js'
import {
  AgentRolePrefs,
  type MemoryPref,
  type ThinkingPref,
} from './AgentRolePrefs.js'
import { AssetQuickActions, partitionArtifacts } from './ChatWorkspaceInfoRail.js'
import { SubagentTaskDetailPortal } from './SubagentLiveDock.js'
import { PlatformRunTable } from './PlatformRunTable.js'
import { SessionDebugPane } from './SessionDebugPane.js'
import { chatArtifactDisplayLabel, type ChatArtifact } from '../lib/chat-artifact.js'
import {
  formatInfoRailTime,
  infoRailScopeLabel,
  type InfoRailScope,
} from '../lib/info-rail-format.js'
import { normalizePlatformRunEntries, type PlatformRunEntry } from '../../lib/right-stage/platform-feedback.js'
import { isRightStageLayoutOpen } from '../../lib/right-stage/right-stage-layout-priority.js'
import { useRightStageStore } from '../../lib/right-stage/use-right-stage.js'
import {
  buildProcessSummary,
  buildVisibleSummaryPanelTabs,
  detectSummaryActivityJump,
  PROCESS_STATE_LABEL,
  resolveEffectiveSummaryPanelTab,
  type ProcessItem,
  type ProcessState,
  type ProcessSummary,
  type SummaryActivityPrev,
} from '../lib/chat-summary-panel-model.js'
import {
  loadChatSummaryPrefs,
  saveChatSummaryExpandPolicy,
  type ChatSummaryDisplayMode,
  type ChatSummaryExpandPolicy,
} from '../lib/chat-summary-panel-prefs.js'
import type {
  CollabSubtaskSnapshot,
  SubagentStreamTask,
  TerminalStreamTask,
  ThreadTodo,
} from '../chat-types.js'
import { formatTaskStatusZh } from '../../lib/task-status-label.js'
import type { AgentAvatarAgent } from '../lib/agent-avatar.js'
import { logChatSummaryPanelShown } from '../lib/chat-turn-timing-log.js'

type Props = {
  displayMode: ChatSummaryDisplayMode
  onDisplayModeChange: (mode: ChatSummaryDisplayMode) => void

  isRunning: boolean
  sessionTitle: string
  /** 当前会话 key：切会话时重置活动 tab，避免串台 */
  sessionKey?: string

  /** 进程区数据源 */
  terminalStreams?: Record<string, TerminalStreamTask> | null
  subagentTasks?: Record<string, SubagentStreamTask> | null
  workflowSubtasks?: CollabSubtaskSnapshot[] | null
  backgroundWorks?: Record<string, import('../chat-types.js').BackgroundWorkStreamItem> | null
  /** 会话 todo_write checklist（进「进程」tab，对齐 ZCode 摘要里的 Todo/进程） */
  planTodos?: ThreadTodo[] | null
  onOpenProcessItem?: (item: ProcessItem) => void
  onStopProcessItem?: (item: ProcessItem) => void

  /** 智能体区（复用旧 AgentPane 载荷） */
  agentLabel: string
  modelLabel: string
  modelName?: string
  agentCode?: string
  agentDescription?: string
  agent?: AgentAvatarAgent | null
  skillNames?: string[]
  toolNames?: string[] | null
  mcpServers?: string[] | null
  knowledgeVaultIds?: string[]
  onPatchCapabilities?: (patch: AgentCapabilityPatch) => Promise<void>
  capabilityBusy?: boolean
  onSwitchAgent?: () => void
  onEditAgent?: () => void
  /** 普通会话：角色设定条（思考 / 记忆 / 提示词；识图跟模型能力） */
  modelSupportsThinking?: boolean | null
  sessionThinkingPref?: ThinkingPref
  /** 本会话记忆总闸；默认 true */
  sessionMemoryEnabled?: boolean
  onApplySessionThinking?: (pref: ThinkingPref) => Promise<void>
  onApplySessionMemory?: (pref: MemoryPref) => Promise<void>
  onMemoryEnabledChange?: (on: boolean) => void
  /** 资产沉淀：记录过程 / 沉淀经验 / 反思 */
  onAssetQuickAction?: (kind: 'episode' | 'craft' | 'journal') => void
  assetQuickBusy?: boolean
  /** ⋯ 菜单：重新拉取智能体/BOT 岗位、能力、提示词 */
  onRefreshEntityInfo?: () => void | Promise<void>
  /** 传给 AgentRolePrefs，强制重拉 SOUL / 系统提示词 */
  roleReloadToken?: number

  /** 更多区：产物 / 平台 / 调试 */
  artifacts?: ChatArtifact[]
  recentArtifacts?: ChatArtifact[]
  artifactFocusId?: string
  platformEntries?: PlatformRunEntry[]
  recentPlatformEntries?: PlatformRunEntry[]
  platformFocusEntryId?: string
  onOpenArtifact?: (item: ChatArtifact) => void
  onRevealArtifact?: (item: ChatArtifact) => void
  obsEnabled?: boolean
  threadId?: string

  /**
   * 员工会话：employeePane 取代「智能体」身份卡（含职责/审批等），
   * 不再单独挂「岗位」Tab；taskPane 仍在更多区。
   */
  isEmployeeSession?: boolean
  employeePane?: ReactNode
  taskPane?: ReactNode
  /** 部门群聊：deptPane 取代身份卡，首 tab 为「群聊」成员名单 */
  isDeptChatSession?: boolean
  deptPane?: ReactNode
}

const PROCESS_STATE_ICON: Record<ProcessState, LucideIcon> = {
  running: CircleDashed,
  completed: CircleCheck,
  failed: CircleX,
  cancelled: CircleSlash,
  pending: CircleDashed,
}

const EXPAND_POLICY_OPTIONS: Array<{ id: ChatSummaryExpandPolicy; label: string }> = [
  { id: 'auto-expand', label: '运行时自动展开' },
  { id: 'sticky', label: '保持面板（不收起）' },
  { id: 'sticky-collapsed', label: '保持收起为气泡' },
]

function ArtifactRows({
  items,
  recentIds,
  focusArtifactId,
  onOpen,
  onReveal,
}: {
  items: ChatArtifact[]
  recentIds: Set<string>
  focusArtifactId: string
  onOpen?: (it: ChatArtifact) => void
  onReveal?: (it: ChatArtifact) => void
}) {
  if (!items.length) return <div className="chat-summary-empty">暂无产物。</div>
  return (
    <ul className="chat-summary-process-list">
      {items.map((it) => {
        const label = chatArtifactDisplayLabel(it)
        const isTurn = recentIds.has(it.id)
        const isLatest = focusArtifactId === it.id
        const scope: InfoRailScope = isLatest ? 'latest' : isTurn ? 'turn' : 'existing'
        const time = formatInfoRailTime(it.updatedAt || it.createdAt)
        return (
          <li key={it.id}>
            <button
              type="button"
              className="chat-summary-process-item"
              title={[label, time ? `时间 ${time}` : '', infoRailScopeLabel(scope)]
                .filter(Boolean)
                .join(' · ')}
              onClick={() => onOpen?.(it)}
              onContextMenu={
                onReveal
                  ? (e) => {
                      e.preventDefault()
                      e.stopPropagation()
                      onReveal(it)
                    }
                  : undefined
              }
            >
              <CircleCheck className="chat-summary-process-icon" aria-hidden />
              <span className="chat-summary-process-main">
                <span className="chat-summary-process-label">{label}</span>
                <span className="chat-summary-process-detail">{time || it.type || '—'}</span>
              </span>
            </button>
          </li>
        )
      })}
    </ul>
  )
}

/** 面板级 tab：智能体 + 进程 + 原「更多」内容合并进同一头部 */
type PanelTab = 'agent' | 'process' | 'artifacts' | 'platform' | 'debug' | 'employee' | 'task'

function MorePane({
  tab,
  artifacts,
  recentArtifacts = [],
  artifactFocusId = '',
  platformEntries = [],
  recentPlatformEntries = [],
  platformFocusEntryId = '',
  onOpenArtifact,
  onRevealArtifact,
  obsEnabled,
  threadId = '',
  isRunning,
  task,
}: {
  tab: PanelTab
  artifacts: ChatArtifact[]
  recentArtifacts?: ChatArtifact[]
  artifactFocusId?: string
  platformEntries?: PlatformRunEntry[]
  recentPlatformEntries?: PlatformRunEntry[]
  platformFocusEntryId?: string
  onOpenArtifact?: (it: ChatArtifact) => void
  onRevealArtifact?: (it: ChatArtifact) => void
  obsEnabled?: boolean
  threadId?: string
  isRunning: boolean
  task?: ReactNode
}) {
  // 沿用旧侧栏的三段分组（最新 / 当前轮次 / 已有），别把结构信息压平
  const grouped = useMemo(
    () => partitionArtifacts(artifacts, recentArtifacts, artifactFocusId),
    [artifacts, recentArtifacts, artifactFocusId],
  )
  const latestId = grouped.latestId

  return (
    <div className="chat-summary-more-body">
      {tab === 'artifacts' ? (
          <>
            {grouped.latestItem ? (
              <>
                <div className="chat-summary-subsection-label">最新产物</div>
                <ArtifactRows
                  items={[grouped.latestItem]}
                  recentIds={grouped.recentIds}
                  focusArtifactId={latestId}
                  onOpen={onOpenArtifact}
                  onReveal={onRevealArtifact}
                />
              </>
            ) : null}
            {grouped.turnItems.length > 0 ? (
              <>
                <div className="chat-summary-subsection-label">当前轮次</div>
                <ArtifactRows
                  items={grouped.turnItems}
                  recentIds={grouped.recentIds}
                  focusArtifactId={latestId}
                  onOpen={onOpenArtifact}
                  onReveal={onRevealArtifact}
                />
              </>
            ) : null}
            {grouped.existing.length > 0 ? (
              <>
                <div className="chat-summary-subsection-label">已有产物</div>
                <ArtifactRows
                  items={grouped.existing}
                  recentIds={grouped.recentIds}
                  focusArtifactId={latestId}
                  onOpen={onOpenArtifact}
                  onReveal={onRevealArtifact}
                />
              </>
            ) : null}
            {!grouped.latestItem &&
            grouped.turnItems.length === 0 &&
            grouped.existing.length === 0 &&
            grouped.all.length > 0 ? (
              <ArtifactRows
                items={grouped.all}
                recentIds={grouped.recentIds}
                focusArtifactId={latestId}
                onOpen={onOpenArtifact}
                onReveal={onRevealArtifact}
              />
            ) : null}
          </>
        ) : null}
        {tab === 'platform' ? (
          <PlatformRunTable
            entries={normalizePlatformRunEntries(platformEntries)}
            recentEntries={normalizePlatformRunEntries(recentPlatformEntries)}
            focusEntryId={platformFocusEntryId}
            emptyText="本次对话暂无平台操作。"
          />
        ) : null}
        {tab === 'debug' && obsEnabled ? (
          <SessionDebugPane threadId={threadId} isRunning={isRunning} />
        ) : null}
        {tab === 'task' ? task : null}
    </div>
  )
}

function formatElapsed(startedAt: number | undefined, now: number): string {
  if (!startedAt) return ''
  const sec = Math.max(0, Math.floor((now - startedAt) / 1000))
  if (sec < 60) return `${sec}s`
  const min = Math.floor(sec / 60)
  const rem = sec % 60
  if (min < 60) return `${min}m ${rem}s`
  const hr = Math.floor(min / 60)
  return `${hr}h ${min % 60}m`
}

function isTodoCompleted(status: string | undefined): boolean {
  const s = String(status || '').trim().toLowerCase()
  return s === 'completed' || s === 'done' || s === 'cancelled' || s === 'canceled' || s === 'skipped'
}

function PlanTodosBlock({ todos }: { todos: ThreadTodo[] }) {
  if (!todos.length) return null
  const done = todos.filter((t) => isTodoCompleted(String(t.status || ''))).length
  return (
    <div className="chat-summary-plan-todos" role="group" aria-label="待办">
      <div className="chat-summary-subsection-label">
        待办
        <span className="chat-summary-plan-todos-count">
          {done} / {todos.length}
        </span>
      </div>
      <ul className="chat-summary-plan-todos-list">
        {todos.map((todo, i) => {
          const status = String(todo.status || '').trim()
          const content = String(todo.content ?? '').trim() || `事项 ${i + 1}`
          const result = String(todo.result ?? '').trim()
          const completed = isTodoCompleted(status)
          return (
            <li
              key={`${status}-${i}-${content.slice(0, 24)}`}
              className={`chat-summary-plan-todos-row${completed ? ' is-done' : ''}`}
            >
              <span className="chat-summary-plan-todos-status" title={formatTaskStatusZh(status)}>
                {completed ? (
                  <CircleCheck aria-hidden className="chat-summary-plan-todos-icon" />
                ) : status.toLowerCase() === 'in_progress' || status.toLowerCase() === 'inprogress' ? (
                  <CircleDashed aria-hidden className="chat-summary-plan-todos-icon is-active" />
                ) : (
                  <CircleSlash aria-hidden className="chat-summary-plan-todos-icon is-pending" />
                )}
              </span>
              <span className="chat-summary-plan-todos-main">
                <span className="chat-summary-plan-todos-label">{content}</span>
                <span className="chat-summary-plan-todos-detail">
                  {result || formatTaskStatusZh(status, { fallback: '待处理' })}
                </span>
              </span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

function ProcessList({
  summary,
  onOpenItem,
  onStopItem,
  onOpenAgentDetail,
}: {
  summary: ProcessSummary
  onOpenItem?: (item: ProcessItem) => void
  onStopItem?: (item: ProcessItem) => void
  /** 子智能体行 → 打开实时流浮层（输出已并入主消息区，旧「切智能体 tab」行为无效） */
  onOpenAgentDetail?: (taskId: string) => void
}) {
  const [now, setNow] = useState(() => Date.now())
  const hasRunning = summary.items.some((it) => it.state === 'running')
  useEffect(() => {
    if (!hasRunning) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [hasRunning])

  if (!summary.items.length) {
    return <div className="chat-summary-empty">当前没有运行中的进程。</div>
  }
  return (
    <ul className="chat-summary-process-list">
      {summary.items.map((it) => {
        const StateIcon = PROCESS_STATE_ICON[it.state]
        const elapsed = it.state === 'running' ? formatElapsed(it.startedAt, now) : ''
        return (
          <li key={it.id} className="chat-summary-process-row">
            <button
              type="button"
              className={`chat-summary-process-item is-${it.state}`}
              title={`${it.label} · ${PROCESS_STATE_LABEL[it.state]}`}
              onClick={() => {
                if (it.kind === 'agent' && onOpenAgentDetail) {
                  const taskId = String((it.source as { taskId?: string } | null)?.taskId || '')
                  if (taskId) {
                    onOpenAgentDetail(taskId)
                    return
                  }
                }
                onOpenItem?.(it)
              }}
            >
              <StateIcon className="chat-summary-process-icon" data-state={it.state} aria-hidden />
              <span className="chat-summary-process-main">
                <span className="chat-summary-process-label">{it.label}</span>
                <span className="chat-summary-process-detail">
                  {elapsed || it.detail || PROCESS_STATE_LABEL[it.state]}
                </span>
              </span>
            </button>
            {it.state === 'running' && it.cancellable && it.workId && onStopItem ? (
              <button
                type="button"
                className="chat-summary-process-stop"
                onClick={(e) => {
                  e.stopPropagation()
                  onStopItem(it)
                }}
              >
                停止
              </button>
            ) : null}
          </li>
        )
      })}
    </ul>
  )
}

function ChatSummaryPanelInner({
  displayMode,
  onDisplayModeChange,
  isRunning,
  sessionTitle,
  sessionKey = '',
  terminalStreams,
  subagentTasks,
  workflowSubtasks,
  backgroundWorks,
  planTodos = null,
  onOpenProcessItem,
  onStopProcessItem,
  agentLabel,
  modelLabel,
  modelName,
  agentCode,
  agentDescription,
  agent,
  skillNames = [],
  toolNames = null,
  mcpServers = null,
  knowledgeVaultIds = [],
  onPatchCapabilities,
  capabilityBusy = false,
  onSwitchAgent,
  onEditAgent,
  modelSupportsThinking = null,
  sessionThinkingPref = 'follow',
  sessionMemoryEnabled = true,
  onApplySessionThinking,
  onApplySessionMemory,
  onMemoryEnabledChange,
  onAssetQuickAction,
  assetQuickBusy = false,
  onRefreshEntityInfo,
  roleReloadToken = 0,
  artifacts = [],
  recentArtifacts = [],
  artifactFocusId = '',
  platformEntries = [],
  recentPlatformEntries = [],
  platformFocusEntryId = '',
  onOpenArtifact,
  onRevealArtifact,
  obsEnabled = false,
  threadId = '',
  isEmployeeSession = false,
  employeePane,
  taskPane,
  isDeptChatSession = false,
  deptPane,
}: Props) {
  const [policy, setPolicy] = useState<ChatSummaryExpandPolicy>('auto-expand')
  const [policyOpen, setPolicyOpen] = useState(false)
  const [refreshBusy, setRefreshBusy] = useState(false)
  const [panelTab, setPanelTab] = useState<PanelTab>('agent')
  /** 进程行点开的子智能体实时流浮层（taskId） */
  const [agentDetailTaskId, setAgentDetailTaskId] = useState<string | null>(null)
  const policyRef = useRef<HTMLDivElement | null>(null)
  const hydrated = useRef(false)
  const activityPrevRef = useRef<SummaryActivityPrev>({
    platformFocus: '',
    artifactFocus: '',
    processRunning: 0,
  })
  /** 首帧只建基线不跳转，避免 key 重挂时把上一会话残留 focus 当成新通知 */
  const activityArmedRef = useRef(false)
  const sessionKeyRef = useRef(String(sessionKey || '').trim())
  // 右栏占宽时：平台/产物通知只切 tab，不自动撑开摘要卡（与右栏互斥）
  const { snapshot: rightStageSnap } = useRightStageStore()
  const rightStageOpen = isRightStageLayoutOpen(rightStageSnap)

  // 展开策略在挂载时读一次偏好，之后由本组件持有并写回。
  // displayMode 由 ChatApp 侧 useState 初始化读同一份偏好，这里不再重复对齐。
  useEffect(() => {
    if (hydrated.current) return
    hydrated.current = true
    const prefs = loadChatSummaryPrefs()
    setPolicy(prefs.expandPolicy)
  }, [])

  // 点外部 / Esc 关掉策略菜单
  useEffect(() => {
    if (!policyOpen) return
    const onDown = (e: MouseEvent) => {
      if (!policyRef.current?.contains(e.target as Node)) setPolicyOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setPolicyOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [policyOpen])

  const summary = useMemo(
    () =>
      buildProcessSummary({
        terminalStreams,
        subagentTasks,
        workflowSubtasks,
        backgroundWorks,
      }),
    [terminalStreams, subagentTasks, workflowSubtasks, backgroundWorks],
  )

  const pickPolicy = useCallback((next: ChatSummaryExpandPolicy) => {
    setPolicy(next)
    saveChatSummaryExpandPolicy(next)
    setUserCollapsed(false)
    setPolicyOpen(false)
  }, [])

  // 手动收起标记：auto-expand 策略下用户手动收起后，运行中不再强制撑开，
  // 直到新进程启动（running 0→>0）或用户手动展开才恢复自动展开语义。
  // 用 state 而非 ref：displayMode 已是 capsule 时点击收起，父级 setState 值不变
  // 不触发重渲染，必须靠本组件自身 state 变化驱动 effectiveMode 重算。
  // 初始跟 displayMode：收起后父级重挂气泡。
  // 若这里仍从 false 起步，auto-expand 会立刻把卡片又撑开。
  const [userCollapsed, setUserCollapsed] = useState(() => displayMode === 'capsule')

  const goPanel = useCallback(() => {
    setUserCollapsed(false)
    onDisplayModeChange('panel')
  }, [onDisplayModeChange])
  const goCapsule = useCallback(() => {
    setUserCollapsed(true)
    onDisplayModeChange('capsule')
  }, [onDisplayModeChange])

  // 切会话：回到智能体 tab；用当帧 focus 做基线（父级清 focus 晚一拍），
  // 吞掉上一会话残留，避免误跳到别人的平台/产物通知。
  useEffect(() => {
    const sk = String(sessionKey || '').trim()
    if (sk === sessionKeyRef.current) return
    sessionKeyRef.current = sk
    setPanelTab('agent')
    setUserCollapsed(false)
    activityPrevRef.current = {
      platformFocus: String(platformFocusEntryId || '').trim(),
      artifactFocus: String(artifactFocusId || '').trim(),
      processRunning: summary.running,
    }
    // 仅 sessionKey 触发；focus/running 取切会话当帧快照作基线
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionKey])

  // 实时跳转：平台 / 产物 / 进程谁最新跟谁；空 focus 也会刷新 prev，避免跨会话同 id 卡死。
  // 首挂若 focus 已在（平台工具先于面板挂载写完），也要从空基线跳一次，不能吞掉。
  useEffect(() => {
    if (!activityArmedRef.current) {
      activityArmedRef.current = true
      activityPrevRef.current = {
        platformFocus: '',
        artifactFocus: '',
        processRunning: 0,
      }
    }
    const { tab, nextPrev } = detectSummaryActivityJump({
      prev: activityPrevRef.current,
      platformFocusId: platformFocusEntryId,
      artifactFocusId,
      processRunning: summary.running,
    })
    const processStarted =
      summary.running > 0 && activityPrevRef.current.processRunning === 0
    activityPrevRef.current = nextPrev
    if (processStarted) setUserCollapsed(false)
    if (!tab) return
    setPanelTab(tab)
    // 右栏开着：让位给专用侧栏，不自动展开摘要通知
    if (rightStageOpen) return
    // 平台/产物/进程通知到了就撑开悬浮卡，胶囊态也要立刻可见
    goPanel()
  }, [platformFocusEntryId, artifactFocusId, summary.running, goPanel, rightStageOpen])

  // 展开策略：胶囊态 + 有进程在跑时自动撑成面板（用户手动收起后尊重选择）。
  // 仅会话 isRunning、尚无进程项时不撑开，避免「还没开终端」就弹出状态卡暗示终端调用。
  // 右栏开着时不自动撑开（优先级：专用侧栏 > 摘要通知）。
  const effectiveMode = useMemo<ChatSummaryDisplayMode>(() => {
    if (displayMode === 'hidden') return 'hidden'
    if (displayMode === 'panel') return 'panel'
    if (rightStageOpen) return 'capsule'
    if (policy === 'auto-expand' && !userCollapsed && summary.running > 0) return 'panel'
    return 'capsule'
  }, [displayMode, policy, userCollapsed, summary.running, rightStageOpen])

  // auto-expand 只改了 effectiveMode 时，通知父级切回 panel，
  // 以便右侧空白从气泡撑成悬浮卡（并让出专用侧栏）。
  useEffect(() => {
    if (displayMode !== 'capsule') return
    if (effectiveMode !== 'panel') return
    if (rightStageOpen) return
    onDisplayModeChange('panel')
  }, [displayMode, effectiveMode, onDisplayModeChange, rightStageOpen])

  // 面板 tab：智能体/员工固定；进程 / 产物 / 平台始终挂着（有计数才显示数字）。
  const withCount = useCallback(
    (n: number, label: string) => (n > 0 ? `${label} ${n}` : label),
    [],
  )
  const visibleArtifacts = useMemo(
    () => artifacts.filter((it) => it.type !== 'platform'),
    [artifacts],
  )
  const panelTabs = useMemo<Array<{ id: PanelTab; label: string }>>(
    () =>
      buildVisibleSummaryPanelTabs({
        isEmployeeSession,
        isDeptChatSession,
        processCount: summary.items.length,
        artifactCount: visibleArtifacts.length,
        platformCount: platformEntries.length,
        showTask: Boolean(isEmployeeSession && taskPane),
        showDebug: obsEnabled,
        withCount,
      }) as Array<{ id: PanelTab; label: string }>,
    [
      withCount,
      summary.items.length,
      visibleArtifacts.length,
      platformEntries.length,
      isEmployeeSession,
      isDeptChatSession,
      taskPane,
      obsEnabled,
    ],
  )

  // tab 失效时回落：切会话清空 / 观测关闭 / 无内容 tab → 智能体。
  const effectivePanelTab: PanelTab = useMemo(
    () =>
      resolveEffectiveSummaryPanelTab(
        panelTab,
        panelTabs.map((t) => t.id),
        { obsEnabled, isEmployeeSession },
      ) as PanelTab,
    [panelTab, panelTabs, obsEnabled, isEmployeeSession],
  )
  // 悬浮卡展开：先挂卡片 DOM（缩放起点），再下一帧加 is-open；
  // 收起：先去掉 is-open 播完缩放，再换成气泡。
  const wantExpanded = effectiveMode === 'panel'
  const [cardOpen, setCardOpen] = useState(() => wantExpanded)
  const [showBubble, setShowBubble] = useState(() => !wantExpanded)
  const closeTimerRef = useRef(0)
  const expandRafRef = useRef(0)

  useEffect(() => {
    if (effectiveMode === 'hidden') return
    if (closeTimerRef.current) {
      window.clearTimeout(closeTimerRef.current)
      closeTimerRef.current = 0
    }
    if (expandRafRef.current) {
      cancelAnimationFrame(expandRafRef.current)
      expandRafRef.current = 0
    }
    if (wantExpanded) {
      setShowBubble(false)
      let cancelled = false
      expandRafRef.current = requestAnimationFrame(() => {
        expandRafRef.current = requestAnimationFrame(() => {
          if (!cancelled) setCardOpen(true)
          expandRafRef.current = 0
        })
      })
      return () => {
        cancelled = true
        if (expandRafRef.current) cancelAnimationFrame(expandRafRef.current)
      }
    }
    setCardOpen(false)
    const reduce =
      typeof window !== 'undefined' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches
    closeTimerRef.current = window.setTimeout(
      () => {
        setShowBubble(true)
        closeTimerRef.current = 0
      },
      reduce ? 0 : 240,
    )
    return () => {
      if (closeTimerRef.current) window.clearTimeout(closeTimerRef.current)
    }
  }, [wantExpanded, effectiveMode])

  const sessionTitleText = String(sessionTitle || '').trim()
  const displayName =
    String(agentLabel || '').trim() ||
    (isDeptChatSession
      ? sessionTitleText || '部门群聊'
      : isEmployeeSession
        ? '未选择 BOT'
        : '未选择 Agent')
  const editTitle = isEmployeeSession ? '点击编辑此 BOT' : '点击编辑此智能体'
  // 员工 / 群聊会话固定当前上下文，不提供切换入口
  const canSwitchAgent =
    Boolean(onSwitchAgent) && !isEmployeeSession && !isDeptChatSession
  const bio = String(agentDescription || '').trim()
  const modelText = String(modelLabel || modelName || '').trim()
  const planTodoList = Array.isArray(planTodos) ? planTodos : []
  const planTodoDone = planTodoList.filter((t) => isTodoCompleted(String(t.status || ''))).length
  const bubbleTitle = summary.items.length
    ? summary.capsuleLabel
    : planTodoList.length
      ? `待办 ${planTodoDone}/${planTodoList.length}`
      : sessionTitleText || '状态'

  // 右上角状态卡展开为 panel 时记中文前端日志（时间 + 展示内容）
  // wantExpanded = effectiveMode === 'panel'，本身已排除 hidden，无需重复判断。
  useEffect(() => {
    if (!wantExpanded) return
    const platformPreview = platformEntries[0]
      ? String(
          (platformEntries[0] as { title?: string; label?: string; action?: string }).title ||
            (platformEntries[0] as { label?: string }).label ||
            (platformEntries[0] as { action?: string }).action ||
            '',
        ).trim()
      : ''
    const artifactPreview = visibleArtifacts[0]
      ? chatArtifactDisplayLabel(visibleArtifacts[0])
      : ''
    logChatSummaryPanelShown({
      sessionKey,
      mode: 'panel',
      tab: effectivePanelTab,
      agentLabel: displayName,
      modelLabel: modelText,
      sessionTitle: sessionTitleText,
      runningCount: summary.running,
      processCount: summary.items.length,
      artifactCount: visibleArtifacts.length,
      platformCount: platformEntries.length,
      reason: displayMode === 'panel' ? 'displayMode=panel' : 'auto-expand',
      contentPreview: platformPreview || artifactPreview || summary.capsuleLabel || bio.slice(0, 120),
    })
  }, [
    wantExpanded,
    effectiveMode,
    effectivePanelTab,
    sessionKey,
    displayName,
    modelText,
    sessionTitleText,
    summary.running,
    summary.items.length,
    summary.capsuleLabel,
    visibleArtifacts,
    platformEntries,
    displayMode,
    bio,
  ])

  if (effectiveMode === 'hidden') return null

  const CapsuleIcon =
    summary.capsuleState === 'running'
      ? CircleDashed
      : summary.capsuleState === 'failed'
        ? TriangleAlert
        : CircleCheck

  return (
    <aside
      className={`chat-summary-float${cardOpen ? ' is-open' : ''}${showBubble ? ' is-bubble' : ''}`}
      data-testid="chat-summary-panel"
      data-state={showBubble ? 'capsule' : 'panel'}
      data-display-mode={effectiveMode}
      data-running-count={summary.running}
      aria-label="状态"
    >
      {showBubble ? (
        <button
          type="button"
          className="chat-summary-bubble"
          data-state={summary.capsuleState}
          aria-label="展开状态面板"
          title={bubbleTitle}
          onClick={goPanel}
        >
          <CapsuleIcon aria-hidden />
        </button>
      ) : (
        <div className="chat-summary-panel is-panel">
          <div className="chat-summary-panel-head">
            <div className="chat-summary-more-tabs" role="tablist" aria-label="状态面板">
              {panelTabs.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  aria-selected={effectivePanelTab === t.id}
                  className={`chat-summary-more-tab${effectivePanelTab === t.id ? ' is-active' : ''}`}
                  onClick={() => setPanelTab(t.id)}
                >
                  {t.label}
                </button>
              ))}
            </div>
            <div className="chat-summary-panel-head-actions">
              <div ref={policyRef} style={{ position: 'relative' }}>
                <button
                  type="button"
                  className="chat-summary-panel-icon-btn"
                  aria-label="状态面板菜单"
                  aria-haspopup="menu"
                  aria-expanded={policyOpen}
                  title="更多"
                  onClick={() => setPolicyOpen((v) => !v)}
                >
                  <Ellipsis aria-hidden />
                </button>
                {policyOpen ? (
                  <div className="chat-summary-policy-menu" role="menu" aria-label="状态面板菜单">
                    {onRefreshEntityInfo ? (
                      <>
                        <button
                          type="button"
                          role="menuitem"
                          className="chat-summary-policy-item"
                          disabled={refreshBusy}
                          onClick={() => {
                            setPolicyOpen(false)
                            setRefreshBusy(true)
                            void Promise.resolve(onRefreshEntityInfo()).finally(() => {
                              setRefreshBusy(false)
                            })
                          }}
                        >
                          <RefreshCw
                            className={`chat-summary-policy-icon${refreshBusy ? ' is-spinning' : ''}`}
                            aria-hidden
                          />
                          {isEmployeeSession || isDeptChatSession
                            ? '刷新 BOT 信息'
                            : '刷新智能体信息'}
                        </button>
                        <div className="chat-summary-policy-sep" role="separator" />
                      </>
                    ) : null}
                    {EXPAND_POLICY_OPTIONS.map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        role="menuitem"
                        className="chat-summary-policy-item"
                        onClick={() => pickPolicy(opt.id)}
                      >
                        {opt.label}
                        {policy === opt.id ? <Check className="chat-summary-policy-check" aria-hidden /> : null}
                      </button>
                    ))}
                  </div>
                ) : null}
              </div>
              <button
                type="button"
                className="chat-summary-panel-icon-btn"
                data-summary-action="collapse"
                aria-label="收起"
                onClick={goCapsule}
              >
                <Minimize2 aria-hidden />
              </button>
            </div>
          </div>

          <div className="chat-summary-panel-scroll">
            {effectivePanelTab === 'agent' ? (
              isDeptChatSession && deptPane ? (
                <div className="chat-summary-agent-body chat-summary-dept-body">
                  {deptPane}
                </div>
              ) : isEmployeeSession && employeePane ? (
                <div className="chat-summary-agent-body chat-summary-employee-body">
                  {employeePane}
                </div>
              ) : (
                <div className="chat-summary-agent-body">
                  <div
                    className={`chat-summary-agent-header${onEditAgent ? ' is-editable' : ''}`}
                    role={onEditAgent ? 'button' : undefined}
                    tabIndex={onEditAgent ? 0 : undefined}
                    title={onEditAgent ? editTitle : undefined}
                    onClick={onEditAgent}
                    onKeyDown={
                      onEditAgent
                        ? (e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault()
                              onEditAgent()
                            }
                          }
                        : undefined
                    }
                  >
                    <span className="chat-summary-agent-portrait">
                      <AgentAvatar
                        agent={agent}
                        agentCode={agentCode || undefined}
                        size={40}
                        title={displayName}
                      />
                      <span className="chat-summary-agent-live" title={isRunning ? '执行中' : '在线'} />
                    </span>
                    <span className="chat-summary-agent-main">
                      <span className="chat-summary-agent-name-row">
                        <span className="chat-summary-agent-name" title={displayName}>
                          {displayName}
                        </span>
                        {onEditAgent ? (
                          <button
                            type="button"
                            className="chat-summary-panel-icon-btn chat-summary-agent-edit-btn"
                            aria-label={editTitle}
                            title={editTitle}
                            onClick={(e) => {
                              e.stopPropagation()
                              onEditAgent()
                            }}
                          >
                            <Pencil aria-hidden />
                          </button>
                        ) : null}
                        {canSwitchAgent ? (
                          <button
                            type="button"
                            className="chat-summary-panel-icon-btn"
                            aria-label="切换 Agent"
                            title="切换 Agent"
                            onClick={(e) => {
                              e.stopPropagation()
                              onSwitchAgent?.()
                            }}
                            style={{ width: 20, height: 20 }}
                          >
                            <ChevronRight aria-hidden />
                          </button>
                        ) : null}
                      </span>
                      {modelText ? (
                        <span className="chat-summary-agent-meta" title={modelText}>
                          {modelText}
                        </span>
                      ) : null}
                    </span>
                  </div>
                  {bio ? (
                    <p className="chat-summary-agent-bio" title={bio}>
                      {bio}
                    </p>
                  ) : null}
                  <AgentRolePrefs
                    agentCode={agentCode}
                    sessionKey={sessionKey}
                    isEmployee={false}
                    thinkingEnabled={
                      sessionThinkingPref === 'on' ? true : sessionThinkingPref === 'off' ? false : null
                    }
                    memoryEnabled={sessionMemoryEnabled !== false}
                    modelSupportsThinking={modelSupportsThinking}
                    onApplySessionThinking={onApplySessionThinking}
                    onApplySessionMemory={onApplySessionMemory}
                    onMemoryEnabledChange={onMemoryEnabledChange}
                    reloadToken={roleReloadToken}
                  />
                  <AgentCapabilityTabs
                    skillNames={skillNames}
                    toolNames={toolNames}
                    mcpServers={mcpServers}
                    knowledgeVaultIds={knowledgeVaultIds}
                    modelName={String(modelName || modelText)}
                    editable={Boolean(onPatchCapabilities && agentCode)}
                    busy={capabilityBusy}
                    onPatch={onPatchCapabilities}
                  />
                  {onAssetQuickAction ? (
                    <AssetQuickActions
                      onAction={onAssetQuickAction}
                      busy={assetQuickBusy}
                    />
                  ) : null}
                </div>
              )
            ) : null}

            {effectivePanelTab === 'process' ? (
              <div className="chat-summary-process-body">
                {planTodoList.length > 0 ? <PlanTodosBlock todos={planTodoList} /> : null}
                {summary.items.length > 0 || planTodoList.length === 0 ? (
                  <ProcessList
                    summary={summary}
                    onOpenItem={onOpenProcessItem}
                    onStopItem={onStopProcessItem}
                    onOpenAgentDetail={(taskId) => {
                      setAgentDetailTaskId(taskId)
                      // 胶囊态也要撑开，否则浮层盖在气泡上看不到入口
                      goPanel()
                    }}
                  />
                ) : null}
              </div>
            ) : null}

            {effectivePanelTab !== 'agent' && effectivePanelTab !== 'process' ? (
              <MorePane
                tab={effectivePanelTab}
                artifacts={artifacts}
                recentArtifacts={recentArtifacts}
                artifactFocusId={artifactFocusId}
                platformEntries={platformEntries}
                recentPlatformEntries={recentPlatformEntries}
                platformFocusEntryId={platformFocusEntryId}
                onOpenArtifact={onOpenArtifact}
                onRevealArtifact={onRevealArtifact}
                obsEnabled={obsEnabled}
                threadId={threadId}
                isRunning={isRunning}
                task={taskPane}
              />
            ) : null}
          </div>
        </div>
      )}
      {agentDetailTaskId ? (
        <SubagentTaskDetailPortal
          task={
            (agentDetailTaskId && subagentTasks && subagentTasks[agentDetailTaskId]) || null
          }
          onClose={() => setAgentDetailTaskId(null)}
        />
      ) : null}
    </aside>
  )
}

export const ChatSummaryPanel = memo(ChatSummaryPanelInner)
