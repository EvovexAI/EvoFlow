import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Pencil } from 'lucide-react'
import { toast } from '../../components/toast.js'
import { toUserFacingError } from '../../lib/user-facing-error.js'
import type { ContextUsageSnapshot } from '../lib/context-usage.js'
import type { CollabTaskSnapshot, TokenTotals } from '../chat-types.js'
import AgentAvatar from './AgentAvatar.js'
import { EmployeeStageAvatar } from './EmployeeStageAvatar.js'
import type { AgentAvatarAgent } from '../lib/agent-avatar.js'
import {
  deptChatSessionKey,
  deptIdFromSessionKey,
  getDeptChatMeta,
  subscribeDeptChatMeta,
  type DeptChatMeta,
} from '../lib/dept-chat-session.js'
import {
  deptMemberWorkSessionKey,
  ensureDeptMemberWorkSessionKey,
} from '../lib/dept-member-work-session.js'
import {
  isDeptGroupStewardCode,
  withDeptGroupSteward,
} from '../lib/dept-group-steward.js'
import {
  deptMemberLiveLabel,
  getDeptGroupLiveActivity,
  getDeptGroupLiveMap,
  getDeptMemberLivePhase,
  requestDeptGroupInsertMention,
  subscribeDeptGroupLive,
  type DeptGroupLiveActivityMap,
  type DeptGroupLiveMap,
  type DeptMemberLivePhase,
} from '../lib/dept-group-live.js'
import { openShellPageInRightStage } from '../../lib/right-stage/open-shell-page-stage.js'
import { DeptGroupVoiceSettings } from './dept-group/DeptGroupVoiceSettings.js'
import {
  ArtifactContextMenuPortal,
  type ArtifactContextMenuState,
} from './ArtifactContextMenuPortal.js'
import {
  chatArtifactDisplayLabel,
  type ChatArtifact,
} from '../lib/chat-artifact.js'
import {
  artifactTimestampMs,
  formatDutyRoundClock,
  formatInfoRailTime,
  inferEmployeeTaskKind,
  infoRailScopeLabel,
  proactiveBusySessionHint,
  shortenTaskId,
  type InfoRailScope,
} from '../lib/info-rail-format.js'
import {
  AgentCapabilityTabs,
  type AgentCapabilityPatch,
} from './AgentCapabilityTabs.js'
import { AgentRolePrefs } from './AgentRolePrefs.js'
import { PlatformRunTable } from './PlatformRunTable.js'
import { SessionDebugPane } from './SessionDebugPane.js'
import {
  normalizePlatformRunEntries,
  type PlatformRunEntry,
} from '../../lib/right-stage/platform-feedback.js'
import { parseProactiveSessionKey } from '../lib/session-list/workspace-groups.js'
import { resolveEmployeeDisplayName } from '../lib/employee-display.js'
import {
  assetsCenterHref,
  effectiveAssetQuickEntity,
  pickAssetQuickEntity,
} from '../lib/asset-quick-entity.js'
import { roleDescIsNameEcho } from '../../lib/proactive-role-card-meta.js'
import {
  agentCodeLabelZh,
  boardTaskId,
  effectiveBoardTaskStatus,
  groupBoardTasksByLane,
  listSessionBoardTasks,
  pickBoardTask,
  resolveOverlayLiveTask,
  riskLevelLabelZh,
  taskSourceLabel,
  type EmployeeBoardTask,
} from '../lib/employee-current-task.js'
import type { EmployeeRoleLike } from '../lib/employee-display.js'
import {
  cronToPlainZh,
  DUTY_SCHEDULE_PRESETS,
  roleScheduleExpr,
  roleScheduleSummary,
} from '../../lib/schedule-panel.js'

/** 普通对话：Agent / 产物 / 调试 / 平台；员工对话：员工 / 任务 / 产物 / 运行 / 调试 / 平台 */
export type InfoRailTab = 'artifacts' | 'context' | 'agent' | 'task' | 'run' | 'employee' | 'platform' | 'debug'

export type EmployeeRailInfo = {
  agentCode: string
  roleName: string
  department?: string
  status?: string
  responsibilities?: string[]
  workspacePath?: string
  modelName?: string
  autonomyLabel?: string
  thinkModeLabel?: string
  /** null = 跟随默认 */
  thinkingEnabled?: boolean | null
  /** null = 跟随模型 */
  visionEnabled?: boolean | null
  /** 记忆总闸；默认开，显式 false 为关 */
  memoryEnabled?: boolean | null
  knowledgeVaultIds?: string[]
  /** 5 字段 cron 或遗留 RRULE */
  heartbeatSchedule?: string
  scheduleSummary?: string
  nextHeartbeatAt?: string
  lastHeartbeatAt?: string
  autoPatrolSuspended?: boolean
}

/** @deprecated prefer ChatArtifact */
export type ArtifactListItem = {
  id: string
  label: string
  kind?: string
}

type Props = {
  tab: InfoRailTab
  isEmployeeSession?: boolean
  sessionTitle: string
  isRunning: boolean
  contextUsage: ContextUsageSnapshot | null
  tokenTotals: TokenTotals | null
  agentLabel: string
  modelLabel: string
  agentCode?: string
  agentDescription?: string
  agent?: AgentAvatarAgent | null
  skillCount?: number
  toolCount?: number
  skillNames?: string[]
  /** null = 全部工具；[] = 未连接 */
  toolNames?: string[] | null
  /** null = 全部 MCP；[] = 未连接 */
  mcpServers?: string[] | null
  knowledgeVaultIds?: string[]
  onPatchCapabilities?: (patch: AgentCapabilityPatch) => Promise<void>
  capabilityBusy?: boolean
  modelName?: string
  artifacts?: ChatArtifact[]
  recentArtifacts?: ChatArtifact[]
  artifactFocusId?: string
  platformEntries?: PlatformRunEntry[]
  recentPlatformEntries?: PlatformRunEntry[]
  platformFocusEntryId?: string
  onOpenArtifact?: (item: ChatArtifact) => void
  onRevealArtifact?: (item: ChatArtifact) => void
  onTabChange?: (tab: InfoRailTab) => void
  onSwitchAgent?: () => void
  /** 打开当前 Agent 编辑器；保存后由 ChatApp 刷新列表 */
  onEditAgent?: () => void
  onManualCompact?: () => void
  manualCompactDisabled?: boolean
  onClose?: () => void
  /** 资产沉淀：记录过程 / 沉淀经验 / 反思（侧栏上下文下方） */
  onAssetQuickAction?: (kind: 'episode' | 'craft' | 'journal') => void
  assetQuickBusy?: boolean
  /** 员工会话：岗位详情 */
  employeeInfo?: EmployeeRailInfo | null
  /** 当前会话 key（解析 taskId / kind） */
  sessionKey?: string
  /** 协作侧栏里已有的主任务快照（优先于 work-board 轮询） */
  liveTask?: CollabTaskSnapshot | null
  /** 运维观测已开启时展示调试 Tab */
  obsEnabled?: boolean
  /** 当前会话 LangGraph thread_id */
  threadId?: string
}

function Row({ label, value, title }: { label: string; value: string; title?: string }) {
  return (
    <div className="react-chat-info-rail-row">
      <span className="react-chat-info-rail-row-label">{label}</span>
      <span
        className="react-chat-info-rail-row-value"
        title={title || value}
      >
        {value}
      </span>
    </div>
  )
}

function EmptyHint({ children }: { children: ReactNode }) {
  return <div className="react-chat-info-rail-empty">{children}</div>
}

export { assetsCenterHref }

type AssetQuickCounts = {
  episode: number
  craft: number
  journal: number
}

async function resolveUserAssetEntity(): Promise<{
  entityType: string
  entityId: string
} | null> {
  try {
    const { api } = await import('../../lib/tauri-api.js')
    const payload = (await api.assetsListEntities()) as {
      entities?: Array<{ entityType?: unknown; entityId?: unknown }>
    }
    const rows = Array.isArray(payload?.entities) ? payload.entities : []
    const me = rows.find((e) => String(e?.entityType || '').toLowerCase() === 'user')
    const myId = String(me?.entityId || '').trim()
    if (myId) return { entityType: 'user', entityId: myId }
  } catch {
    /* ignore — counts stay hidden */
  }
  return null
}

async function countTreeFiles(
  entityType: string,
  entityId: string,
  path: string,
): Promise<number> {
  try {
    const { api } = await import('../../lib/tauri-api.js')
    const data = (await api.assetsListTree({ entityType, entityId, path })) as {
      entries?: Array<{ kind?: string }>
    }
    const entries = Array.isArray(data?.entries) ? data.entries : []
    return entries.filter((e) => String(e?.kind || '') === 'file').length
  } catch {
    return 0
  }
}

/** 资产沉淀（记录过程 / 沉淀经验 / 反思 / 查看资产中心）—— 状态面板智能体区复用 */
export function AssetQuickActions({
  onAction,
  busy = false,
  entityType = null,
  entityId = null,
}: {
  onAction: (kind: 'episode' | 'craft' | 'journal') => void
  busy?: boolean
  /** 员工会话：employee + agent_code；普通会话可省略（落到「我」） */
  entityType?: string | null
  entityId?: string | null
}) {
  const [resolvedEntity, setResolvedEntity] = useState<{
    entityType: string
    entityId: string
  } | null>(() => {
    const picked = pickAssetQuickEntity({ entityType, entityId })
    return picked && picked !== 'pending' ? picked : null
  })
  const [counts, setCounts] = useState<AssetQuickCounts | null>(null)
  const prevBusyRef = useRef(busy)
  const refreshGenRef = useRef(0)

  const effective = effectiveAssetQuickEntity({
    entityType,
    entityId,
    resolved: resolvedEntity,
  })
  const employeePending =
    pickAssetQuickEntity({ entityType, entityId }) === 'pending'
  // pending 时不要给裸 `#/assets`（会落到「我」）；等 agent_code 齐了再出链
  const href = employeePending ? null : assetsCenterHref(effective || undefined)
  const linkTitle =
    employeePending
      ? '员工身份加载中，稍后可打开其资产中心'
      : effective?.entityType === 'employee' && effective.entityId
        ? `打开「${effective.entityId}」的资产中心`
        : '打开资产中心'

  const refreshCounts = useCallback(async () => {
    const gen = ++refreshGenRef.current
    const picked = pickAssetQuickEntity({ entityType, entityId })
    if (picked === 'pending') {
      // 员工码尚未到：清空串台数字，等下一轮；绝不回落「我」
      setResolvedEntity(null)
      setCounts(null)
      return
    }
    let ent = picked
    if (!ent) {
      ent = await resolveUserAssetEntity()
    }
    if (gen !== refreshGenRef.current) return
    if (!ent) {
      setCounts(null)
      return
    }
    setResolvedEntity(ent)
    const [episode, craft, journal] = await Promise.all([
      countTreeFiles(ent.entityType, ent.entityId, 'memory/episodic'),
      countTreeFiles(ent.entityType, ent.entityId, 'craft'),
      countTreeFiles(ent.entityType, ent.entityId, 'memory/journal'),
    ])
    if (gen !== refreshGenRef.current) return
    setCounts({ episode, craft, journal })
  }, [entityType, entityId])

  useEffect(() => {
    void refreshCounts()
  }, [refreshCounts])

  // 沉淀动作结束后再拉一次（Agent 写盘可能稍晚，仍尽量刷新）
  useEffect(() => {
    const wasBusy = prevBusyRef.current
    prevBusyRef.current = busy
    if (wasBusy && !busy) {
      const t = window.setTimeout(() => {
        void refreshCounts()
      }, 1200)
      return () => window.clearTimeout(t)
    }
    return undefined
  }, [busy, refreshCounts])

  const countLabel = (n: number | undefined) =>
    counts == null || n == null ? null : (
      <span className="react-chat-asset-quick-count" aria-hidden>
        {n}
      </span>
    )

  return (
    <section className="react-chat-asset-quick" aria-label="资产沉淀">
      <div className="react-chat-asset-quick-label">资产沉淀</div>
      <div className="react-chat-asset-quick-actions">
        <button
          type="button"
          className="react-chat-asset-quick-btn"
          disabled={busy}
          title={
            counts
              ? `把当前对话过程记下来（已有 ${counts.episode} 条）`
              : '把当前对话过程记下来，方便以后回顾'
          }
          onClick={() => onAction('episode')}
        >
          记录过程
          {countLabel(counts?.episode)}
        </button>
        <button
          type="button"
          className="react-chat-asset-quick-btn"
          disabled={busy}
          title={
            counts
              ? `让 Agent 根据对话沉淀经验（已有 ${counts.craft} 条）`
              : '让 Agent 根据对话沉淀经验'
          }
          onClick={() => onAction('craft')}
        >
          沉淀经验
          {countLabel(counts?.craft)}
        </button>
        <button
          type="button"
          className="react-chat-asset-quick-btn"
          disabled={busy}
          title={
            counts
              ? `让 Agent 根据对话写反思（已有 ${counts.journal} 条）`
              : '让 Agent 根据对话写反思'
          }
          onClick={() => onAction('journal')}
        >
          反思
          {countLabel(counts?.journal)}
        </button>
      </div>
      {href ? (
        <a className="react-chat-asset-quick-link" href={href} title={linkTitle}>
          查看资产中心 →
        </a>
      ) : (
        <span className="react-chat-asset-quick-link is-pending" title={linkTitle}>
          查看资产中心 →
        </span>
      )}
    </section>
  )
}

function typeGlyph(type?: string): string {
  const t = String(type || '').toLowerCase()
  if (t === 'image') return '🖼'
  if (t === 'video') return '🎬'
  if (t === 'url') return '🔗'
  if (t === 'html') return '🌐'
  if (t === 'text') return '📝'
  return '📄'
}

function ArtifactList({
  items,
  focusArtifactId = '',
  recentIds = new Set<string>(),
  latestId = '',
  onOpenArtifact,
  onRevealArtifact: _onRevealArtifact,
  onMenu,
}: {
  items: ChatArtifact[]
  focusArtifactId?: string
  recentIds?: Set<string>
  latestId?: string
  onOpenArtifact?: (item: ChatArtifact) => void
  onRevealArtifact?: (item: ChatArtifact) => void
  onMenu: (menu: ArtifactContextMenuState) => void
}) {
  return (
    <ul className="react-chat-info-rail-artifact-list">
      {items.map((it) => {
        const label = chatArtifactDisplayLabel(it)
        const meta = it.url && !it.path ? it.url : it.path || it.type
        const active = focusArtifactId && focusArtifactId === it.id
        const timeStr = formatInfoRailTime(it.updatedAt || it.createdAt)
        const isLatest = latestId && latestId === it.id
        const isTurn = recentIds.has(it.id)
        const scope: InfoRailScope = isLatest ? 'latest' : isTurn ? 'turn' : 'existing'
        const titleParts = [meta, timeStr ? `时间 ${timeStr}` : '', infoRailScopeLabel(scope)].filter(Boolean)
        return (
          <li key={it.id} className={`react-chat-info-rail-artifact-item${active ? ' is-active' : ''}`}>
            <button
              type="button"
              className="react-chat-info-rail-artifact-btn"
              title={titleParts.join(' · ')}
              onClick={() => onOpenArtifact?.(it)}
              onContextMenu={(e) => {
                e.preventDefault()
                e.stopPropagation()
                onMenu({ item: it, x: e.clientX, y: e.clientY })
              }}
            >
              <span className="react-chat-info-rail-artifact-glyph" aria-hidden>
                {typeGlyph(it.type)}
              </span>
              <span className="react-chat-info-rail-artifact-main">
                <span className="react-chat-info-rail-artifact-label">{label}</span>
                <span className="react-chat-info-rail-artifact-meta">
                  {timeStr ? (
                    <span className="react-chat-info-rail-artifact-time">{timeStr}</span>
                  ) : (
                    <span className="react-chat-info-rail-artifact-time is-empty">—</span>
                  )}
                </span>
              </span>
            </button>
          </li>
        )
      })}
    </ul>
  )
}

/** 产物分区：最新 / 当前轮次 / 已有 —— 状态面板「更多」区复用 */
export function partitionArtifacts(items: ChatArtifact[], recentItems: ChatArtifact[], focusArtifactId: string) {
  const all = items.filter((it) => it.type !== 'platform')
  const recent = recentItems.filter((it) => it.type !== 'platform')
  const recentIds = new Set(recent.map((it) => it.id))

  let latestId = String(focusArtifactId || '').trim()
  if (!latestId && all.length) {
    let bestMs = -1
    for (const it of all) {
      const ms = artifactTimestampMs(it)
      if (ms >= bestMs) {
        bestMs = ms
        latestId = it.id
      }
    }
    if (bestMs <= 0) latestId = all[all.length - 1]?.id || ''
  }

  // 最新产物单独置顶展示后，就不再重复出现在「当前轮次 / 已有产物」分区
  const existing = all.filter((it) => it.id !== latestId && !recentIds.has(it.id))
  const turnItems = recent.filter((it) => it.id !== latestId)
  const latestItem = latestId ? all.find((it) => it.id === latestId) || null : null

  return { all, recentIds, existing, turnItems, latestItem, latestId }
}

function ArtifactsPane({
  items,
  recentItems = [],
  focusArtifactId = '',
  onOpenArtifact,
  onRevealArtifact,
}: {
  items: ChatArtifact[]
  recentItems?: ChatArtifact[]
  focusArtifactId?: string
  onOpenArtifact?: (item: ChatArtifact) => void
  onRevealArtifact?: (item: ChatArtifact) => void
}) {
  const [menu, setMenu] = useState<ArtifactContextMenuState | null>(null)

  if (!items.length) {
    return <EmptyHint>本次对话暂无产物。Agent 交付时会出现在这里。</EmptyHint>
  }

  const openUrl = (item: ChatArtifact) => {
    const url = String(item.url || '').trim()
    if (!url) return
    try {
      window.open(url, '_blank', 'noopener,noreferrer')
    } catch {
      /* ignore */
    }
  }

  const { all, recentIds, existing, turnItems, latestItem, latestId } = partitionArtifacts(
    items,
    recentItems,
    focusArtifactId,
  )

  const renderList = (listItems: ChatArtifact[]) => (
    <ArtifactList
      items={listItems}
      focusArtifactId={focusArtifactId}
      recentIds={recentIds}
      latestId={latestId}
      onOpenArtifact={onOpenArtifact}
      onRevealArtifact={onRevealArtifact}
      onMenu={setMenu}
    />
  )

  return (
    <>
      {latestItem ? (
        <>
          <div className="react-chat-info-rail-subsection-label">最新产物</div>
          {renderList([latestItem])}
        </>
      ) : null}
      {turnItems.length > 0 ? (
        <>
          <div className="react-chat-info-rail-subsection-label">当前轮次</div>
          {renderList(turnItems)}
        </>
      ) : null}
      {existing.length > 0 ? (
        <>
          <div className="react-chat-info-rail-subsection-label">已有产物</div>
          {renderList(existing)}
        </>
      ) : null}
      {!latestItem && turnItems.length === 0 && existing.length === 0 && all.length > 0
        ? renderList(all)
        : null}
      <ArtifactContextMenuPortal
        menu={menu}
        onClose={() => setMenu(null)}
        onOpen={onOpenArtifact}
        onReveal={onRevealArtifact}
        onOpenUrl={openUrl}
      />
    </>
  )
}

function AgentPane({
  agentLabel,
  modelLabel,
  modelName,
  agentCode,
  agentDescription,
  agent,
  skillNames,
  toolNames,
  mcpServers = null,
  knowledgeVaultIds = [],
  onSwitchAgent,
  onEditAgent,
  onPatchCapabilities,
  capabilityBusy = false,
  contextUsage = null,
  tokenTotals = null,
  onManualCompact,
  manualCompactDisabled = false,
  onAssetQuickAction,
  assetQuickBusy = false,
}: {
  agentLabel: string
  modelLabel: string
  modelName?: string
  agentCode?: string
  agentDescription?: string
  agent?: AgentAvatarAgent | null
  skillNames: string[]
  toolNames?: string[] | null
  mcpServers?: string[] | null
  knowledgeVaultIds?: string[]
  onSwitchAgent?: () => void
  onEditAgent?: () => void
  onPatchCapabilities?: (patch: AgentCapabilityPatch) => Promise<void>
  capabilityBusy?: boolean
  contextUsage?: ContextUsageSnapshot | null
  tokenTotals?: TokenTotals | null
  onManualCompact?: () => void
  manualCompactDisabled?: boolean
  onAssetQuickAction?: (kind: 'episode' | 'craft' | 'journal') => void
  assetQuickBusy?: boolean
}) {
  const displayName = String(agentLabel || '').trim() || '未选择 Agent'
  const bio = String(agentDescription || '').trim()
  const code = String(agentCode || '').trim()
  const tokenizerModel = String(modelName || modelLabel || '').trim()

  return (
    <div className="react-chat-agent-pane">
      <header className="react-chat-agent-profile">
        <div
          className={`react-chat-agent-profile-top${onEditAgent ? ' is-editable' : ''}`}
          role={onEditAgent ? 'button' : undefined}
          tabIndex={onEditAgent ? 0 : undefined}
          title={onEditAgent ? '点击编辑此智能体' : undefined}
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
          <div className="react-chat-agent-profile-portrait">
            <AgentAvatar
              agent={agent}
              agentCode={code || undefined}
              size={44}
              className="react-chat-agent-profile-avatar"
              title={onEditAgent ? '点击编辑此智能体' : displayName}
            />
            <span className="react-chat-agent-profile-live is-online" title="在线" aria-hidden />
          </div>
          <div className="react-chat-agent-profile-main">
            <div className="react-chat-agent-profile-name-row">
              <h2 className="react-chat-agent-profile-name" title={displayName}>
                {displayName}
              </h2>
              {onEditAgent ? (
                <button
                  type="button"
                  className="react-chat-agent-edit-btn"
                  onClick={(e) => {
                    e.stopPropagation()
                    onEditAgent()
                  }}
                  aria-label="点击编辑此智能体"
                  title="点击编辑此智能体"
                >
                  <Pencil size={14} strokeWidth={1.75} aria-hidden />
                </button>
              ) : null}
              {onSwitchAgent ? (
                <button
                  type="button"
                  className="react-chat-agent-switch"
                  onClick={(e) => {
                    e.stopPropagation()
                    onSwitchAgent()
                  }}
                  aria-label="切换 Agent"
                  title="切换 Agent"
                >
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden>
                    <path
                      d="M3.5 5.5h7.2M8.2 3l2.5 2.5L8.2 8M12.5 10.5H5.3M7.8 8l-2.5 2.5L7.8 13"
                      stroke="currentColor"
                      strokeWidth="1.4"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                </button>
              ) : null}
            </div>
            {modelLabel ? (
              <div className="react-chat-agent-profile-meta" title={modelLabel}>
                {modelLabel}
              </div>
            ) : null}
          </div>
        </div>
        {bio ? (
          <p
            className={`react-chat-agent-profile-bio${onEditAgent ? ' is-editable' : ''}`}
            title={onEditAgent ? '点击编辑此智能体' : bio}
            role={onEditAgent ? 'button' : undefined}
            tabIndex={onEditAgent ? 0 : undefined}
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
            {bio}
          </p>
        ) : null}
      </header>

      <AgentCapabilityTabs
        skillNames={skillNames}
        toolNames={toolNames}
        mcpServers={mcpServers}
        knowledgeVaultIds={knowledgeVaultIds}
        modelName={tokenizerModel}
        editable={Boolean(onPatchCapabilities && code)}
        busy={capabilityBusy}
        onPatch={onPatchCapabilities}
      />

      {onAssetQuickAction ? (
        <AssetQuickActions onAction={onAssetQuickAction} busy={assetQuickBusy} />
      ) : null}
    </div>
  )
}

const TASK_STATUS_ZH: Record<string, string> = {
  executing: '执行中',
  in_progress: '执行中',
  running: '执行中',
  active: '执行中',
  pending: '待开始',
  proposed: '待开始',
  todo: '待开始',
  paused: '已暂停',
  pending_approval: '待审批',
  req_confirm: '待审批',
  waiting_user: '待你确认',
  completed: '已完成',
  done: '已完成',
  success: '已完成',
  reviewed: '已完成',
  failed: '失败',
  error: '失败',
  timed_out: '超时',
  cancelled: '已取消',
  canceled: '已取消',
  rejected: '已拒绝',
}

function normalizeTaskStatus(raw: string | undefined | null): string {
  return String(raw || '')
    .trim()
    .toLowerCase()
    .replace(/\s+/g, '_')
}

function taskStatusLabel(raw: string | undefined | null): string {
  const s = normalizeTaskStatus(raw)
  if (!s) return '未知'
  return TASK_STATUS_ZH[s] || s
}

function taskStatusTone(raw: string | undefined | null): string {
  const s = normalizeTaskStatus(raw)
  if (/execut|progress|running|active/.test(s)) return 'progress'
  if (/complete|done|success|reviewed/.test(s)) return 'completed'
  if (/fail|error|timed|reject/.test(s)) return 'failed'
  if (/pending_approval|confirm|waiting/.test(s)) return 'pending'
  if (/cancel/.test(s)) return 'cancelled'
  if (/pause/.test(s)) return 'paused'
  return 'pending'
}

function coerceProgress(raw: unknown): number | null {
  const n = Number(raw)
  if (!Number.isFinite(n) || n < 0) return null
  if (n <= 1) return Math.round(n * 100)
  return Math.min(100, Math.round(n))
}

function roleStatusLabel(
  roleBusy: boolean,
  isRunning: boolean,
  busyOnOtherSession: boolean,
): string {
  if (isRunning) return '执行中'
  if (roleBusy && busyOnOtherSession) return '值班中'
  if (roleBusy) return '忙碌'
  return '空闲'
}

/** 下次巡检相对时间（过去/将来）；解析失败返回空串。 */
function formatRelativeHeartbeat(iso: string | undefined | null): string {
  const raw = String(iso || '').trim()
  if (!raw) return ''
  const t = Date.parse(raw)
  if (!Number.isFinite(t)) return ''
  const diffMs = t - Date.now()
  const abs = Math.abs(diffMs)
  const mins = Math.round(abs / 60_000)
  const hours = Math.round(abs / 3_600_000)
  const days = Math.round(abs / 86_400_000)
  let unit = ''
  if (mins < 1) unit = '不到 1 分钟'
  else if (mins < 60) unit = `${mins} 分钟`
  else if (hours < 48) unit = `${hours} 小时`
  else unit = `${days} 天`
  return diffMs >= 0 ? `${unit}后` : `${unit}前`
}

function TaskLaneList({
  title,
  items,
  focusedId,
  onSelect,
  collapsed = false,
  previewLimit = 4,
  /** 当前会话正在跑时，把仍标 pending 的聚焦任务显示为执行中 */
  runningFocusId = '',
}: {
  title: string
  items: EmployeeBoardTask[]
  focusedId: string
  onSelect: (id: string) => void
  /** 默认收起（已处理） */
  collapsed?: boolean
  previewLimit?: number
  runningFocusId?: string
}) {
  const [open, setOpen] = useState(!collapsed)
  if (!items.length) return null
  const visible = open ? items.slice(0, previewLimit) : []
  const more = Math.max(0, items.length - previewLimit)
  const body = (
    <>
      <ul className="react-chat-session-task-list-body">
        {visible.map((t, idx) => {
          const id = boardTaskId(t)
          const name = String(t.name || '').trim() || '未命名'
          const live = Boolean(runningFocusId && id && id === runningFocusId)
          const st = taskStatusLabel(
            effectiveBoardTaskStatus(t.status, { isRunning: live }),
          )
          const active = Boolean(id && id === focusedId)
          return (
            <li key={id || `lane-task-${idx}`}>
              <button
                type="button"
                className={`react-chat-session-task-item${active ? ' is-active' : ''}`}
                title={id || name}
                aria-current={active ? 'true' : undefined}
                onClick={() => {
                  if (id) onSelect(id)
                }}
              >
                <span className="react-chat-session-task-item-name">{name}</span>
                <span className="react-chat-session-task-item-status">{st}</span>
              </button>
            </li>
          )
        })}
      </ul>
      {open && more > 0 ? (
        <div className="react-chat-session-task-more">还有 {more} 项…</div>
      ) : null}
    </>
  )
  if (collapsed) {
    return (
      <details
        className="react-chat-session-task-list is-fold"
        aria-label={title}
        open={open}
        onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}
      >
        <summary className="react-chat-session-task-list-head">
          {title}
          <span className="react-chat-session-task-list-count">{items.length}</span>
        </summary>
        {body}
      </details>
    )
  }
  return (
    <div className="react-chat-session-task-list" aria-label={title}>
      <div className="react-chat-session-task-list-head">
        {title}
        <span className="react-chat-session-task-list-count">{items.length}</span>
      </div>
      {body}
    </div>
  )
}

/** 员工对话「当前任务」Pane —— 由状态面板「更多」区复用 */
export function TaskPane({
  sessionTitle,
  isRunning,
  tokenTotals: _tokenTotals,
  agentCode,
  sessionKey,
  liveTask = null,
}: {
  sessionTitle: string
  isRunning: boolean
  tokenTotals: TokenTotals | null
  agentCode?: string
  sessionKey?: string
  liveTask?: CollabTaskSnapshot | null
}) {
  const parsed = useMemo(
    () => parseProactiveSessionKey(sessionKey),
    [sessionKey],
  )
  // 只对 proactive:* 会话 / 明确员工 agentCode 拉 busy·work-board；跳过 main 等普通智能体
  const code = String(parsed.agentCode || '').trim() || (
    String(sessionKey || '').trim().startsWith('proactive:')
      ? String(agentCode || '').trim()
      : ''
  )
  /** 会话可关联多任务：手动 focus；默认跟最近活跃 */
  const hintTaskId = String(parsed.taskId || '').trim()
  const [focusTaskId, setFocusTaskId] = useState('')
  const [boardTasks, setBoardTasks] = useState<EmployeeBoardTask[]>([])
  const [boardTask, setBoardTask] = useState<EmployeeBoardTask | null>(null)
  const [pendingApprovals, setPendingApprovals] = useState(0)
  const [showTechDetails, setShowTechDetails] = useState(false)
  const [showTaskDetail, setShowTaskDetail] = useState(false)
  const [showMoreInfo, setShowMoreInfo] = useState(false)
  const [roleMissing, setRoleMissing] = useState(false)
  const [loading, setLoading] = useState(false)
  const [roleBusy, setRoleBusy] = useState(false)
  const [busySessionKey, setBusySessionKey] = useState('')
  const [busyRoundId, setBusyRoundId] = useState('')
  const [noteDraft, setNoteDraft] = useState('')
  const [noteDirty, setNoteDirty] = useState(false)
  const [noteSaving, setNoteSaving] = useState(false)
  const [boardReloadNonce, setBoardReloadNonce] = useState(0)
  const [roleDirectory, setRoleDirectory] = useState<EmployeeRoleLike[]>([])
  const [agentDirectory, setAgentDirectory] = useState<
    Array<{ agent_code?: string; agent_name?: string }>
  >([])

  useEffect(() => {
    setFocusTaskId('')
    setShowTaskDetail(false)
    setShowMoreInfo(false)
    setNoteDraft('')
    setNoteDirty(false)
  }, [sessionKey])

  useEffect(() => {
    setRoleMissing(false)
  }, [code])

  // 执行人 / 提起人：用 roles + agents 解析中文名，避免侧栏露出 agent_code
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const { api } = await import('../../lib/tauri-api.js')
        const [rolesRes, agentsRes] = await Promise.all([
          api.proactiveListRoles?.().catch(() => null) ??
            api.proactiveRoles?.().catch(() => null) ??
            Promise.resolve(null),
          api.listAgents?.().catch(() => null) ?? Promise.resolve(null),
        ])
        if (cancelled) return
        const rolesRaw = Array.isArray(rolesRes)
          ? rolesRes
          : Array.isArray((rolesRes as { roles?: unknown })?.roles)
            ? (rolesRes as { roles: unknown[] }).roles
            : []
        const agentsRaw = Array.isArray(agentsRes)
          ? agentsRes
          : Array.isArray((agentsRes as { agents?: unknown })?.agents)
            ? (agentsRes as { agents: unknown[] }).agents
            : []
        setRoleDirectory(
          rolesRaw.map((r: any) => ({
            agent_code: String(r?.agent_code || '').trim(),
            role_name: String(r?.role_name || '').trim() || null,
            agent_name: String(r?.agent_name || '').trim() || null,
          })),
        )
        setAgentDirectory(
          agentsRaw.map((a: any) => ({
            agent_code: String(a?.agent_code || a?.id || '').trim(),
            agent_name: String(a?.agent_name || a?.name || '').trim(),
          })),
        )
      } catch {
        /* ignore */
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  const sessionTaskList = useMemo(() => {
    const liveHint = String(liveTask?.taskId || '').trim()
    return listSessionBoardTasks(
      boardTasks,
      String(sessionKey || ''),
      [hintTaskId, focusTaskId, liveHint].filter(Boolean),
      10,
    )
  }, [boardTasks, sessionKey, hintTaskId, focusTaskId, liveTask?.taskId])

  const preferredTaskId = String(focusTaskId || hintTaskId || '').trim()
  const pinnedLive = useMemo(
    () =>
      resolveOverlayLiveTask(
        String(boardTaskId(boardTask) || preferredTaskId),
        liveTask,
      ),
    [boardTask, preferredTaskId, liveTask],
  )

  useEffect(() => {
    if (!code || roleMissing) {
      setBoardTask(null)
      setBoardTasks([])
      setRoleBusy(false)
      setBusySessionKey('')
      setBusyRoundId('')
      setPendingApprovals(0)
      return
    }
    let cancelled = false
    let busyTimer: ReturnType<typeof setInterval> | null = null
    let boardTimer: ReturnType<typeof setInterval> | null = null

    const isRoleNotFound = (err: unknown) => {
      const e = err as { status?: number; message?: string } | null
      if (Number(e?.status) === 404) return true
      return /role\s+['"]?[\w.-]+['"]?\s+not found/i.test(String(e?.message || err || ''))
    }

    const applyBusy = (busyRes: any) => {
      setRoleBusy(Boolean(busyRes?.busy || busyRes?.is_busy))
      setBusySessionKey(String(busyRes?.current_session_key || '').trim())
      setBusyRoundId(String(busyRes?.current_round_id || '').trim())
      return busyRes
    }

    const applyBoard = (boardRes: any, busySessionHint: string) => {
      const tasks = Array.isArray(boardRes?.tasks)
        ? (boardRes.tasks as EmployeeBoardTask[])
        : []
      setBoardTasks(tasks)
      setPendingApprovals(
        Array.isArray(boardRes?.pending_approvals)
          ? boardRes.pending_approvals.length
          : Number(boardRes?.counts?.pending_approvals || 0) || 0,
      )
      const liveHint = String(liveTask?.taskId || '').trim()
      const listed = listSessionBoardTasks(
        tasks,
        String(sessionKey || ''),
        [hintTaskId, focusTaskId, liveHint].filter(Boolean),
        10,
      )
      // 新对话无关联：默认空态；用户点选列表任务（focusTaskId）后仍可聚焦
      setBoardTask(
        listed.scoped || String(focusTaskId || '').trim()
          ? pickBoardTask(
              listed.items,
              hintTaskId,
              busySessionHint,
              focusTaskId,
            )
          : null,
      )
    }

    const loadBusy = async () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      try {
        const { api } = await import('../../lib/tauri-api.js')
        const busyRes = await api.proactiveRoleBusy(code)
        if (cancelled || !busyRes) return
        if (busyRes.missing) {
          setRoleMissing(true)
          return
        }
        applyBusy(busyRes)
      } catch (err) {
        if (isRoleNotFound(err)) {
          setRoleMissing(true)
          return
        }
        /* ignore transient */
      }
    }

    const loadBoard = async (silent: boolean) => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      if (!silent) setLoading(true)
      try {
        const { api } = await import('../../lib/tauri-api.js')
        const [busyRes, boardRes] = await Promise.all([
          api.proactiveRoleBusy(code).catch((err: unknown) => {
            if (isRoleNotFound(err)) throw err
            return null
          }),
          api.proactiveRoleWorkBoard(code, 80).catch((err: unknown) => {
            if (isRoleNotFound(err)) throw err
            return null
          }),
        ])
        if (cancelled) return
        if (busyRes?.missing || boardRes?.missing) {
          setRoleMissing(true)
          setBoardTask(null)
          setBoardTasks([])
          return
        }
        const hint = String(applyBusy(busyRes)?.current_session_key || '').trim()
        if (boardRes) applyBoard(boardRes, hint)
      } catch (err) {
        if (isRoleNotFound(err)) {
          setRoleMissing(true)
          if (!cancelled) {
            setBoardTask(null)
            setBoardTasks([])
          }
          return
        }
        if (!cancelled) {
          setBoardTask(null)
          setBoardTasks([])
        }
      } finally {
        if (!cancelled && !silent) setLoading(false)
      }
    }

    const clearTimers = () => {
      if (busyTimer) {
        clearInterval(busyTimer)
        busyTimer = null
      }
      if (boardTimer) {
        clearInterval(boardTimer)
        boardTimer = null
      }
    }

    const startTimers = () => {
      clearTimers()
      // 员工任务看板 SSOT：对话执行中加快刷新，便于 tasks.progress/state 尽快反映到侧栏
      const busyMs = isRunning ? 8_000 : 20_000
      const boardMs = isRunning ? 10_000 : 25_000
      busyTimer = setInterval(() => {
        void loadBusy()
      }, busyMs)
      boardTimer = setInterval(() => {
        void loadBoard(true)
      }, boardMs)
    }

    void loadBoard(false)
    startTimers()

    const onVisibility = () => {
      if (typeof document === 'undefined') return
      if (document.visibilityState === 'hidden') {
        clearTimers()
        return
      }
      void loadBusy()
      startTimers()
    }
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisibility)
    }

    return () => {
      cancelled = true
      clearTimers()
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisibility)
      }
    }
  }, [code, hintTaskId, focusTaskId, isRunning, sessionKey, liveTask?.taskId, roleMissing, boardReloadNonce])

  const focusedId = boardTaskId(boardTask)
  const title =
    String(pinnedLive?.name || boardTask?.name || sessionTitle || '').trim() ||
    (parsed.kind === 'chat' ? '自由对话' : '未命名任务')
  const taskKind = inferEmployeeTaskKind(title, parsed.kind)
  const currentSk = String(sessionKey || '').trim()
  const busyOnThisSession = Boolean(
    roleBusy && busySessionKey && busySessionKey === currentSk,
  )
  const busyOnOtherSession = Boolean(
    roleBusy && busySessionKey && busySessionKey !== currentSk,
  )
  // 看板行常停在 pending，但对话已在跑 → 侧栏按执行中展示
  const statusRaw = effectiveBoardTaskStatus(
    String(pinnedLive?.status || boardTask?.status || '').trim() ||
      (parsed.kind === 'chat' && !isRunning ? 'idle' : ''),
    { isRunning, roleBusyOnSession: busyOnThisSession },
  )
  const statusZh =
    statusRaw === 'idle' ? '空闲' : taskStatusLabel(statusRaw)
  const tone = statusRaw === 'idle' ? 'idle' : taskStatusTone(statusRaw)
  const taskDone = /complete|done|success|reviewed/i.test(statusRaw)
  const busyHint = proactiveBusySessionHint(busySessionKey, currentSk)
  const roundClock = formatDutyRoundClock(busyRoundId || boardTask?.round_id)
  const progress =
    coerceProgress(pinnedLive?.progress) ??
    coerceProgress(boardTask?.progress) ??
    (isRunning
      ? null
      : taskDone
        ? 100
        : null)
  const desc = String(
    boardTask?.description || boardTask?.plan_goal || pinnedLive?.planGoal || '',
  ).trim()
  const summary = String(boardTask?.summary || boardTask?.result || '').trim()
  const taskId = String(focusedId || preferredTaskId || pinnedLive?.taskId || '').trim()
  const working = isRunning || busyOnThisSession || (!taskDone && tone === 'progress')
  const roleStatus = roleStatusLabel(roleBusy, isRunning, busyOnOtherSession)
  const hasTechDetails = Boolean(taskId || busyRoundId)
  const sourceLabel =
    String(boardTask?.source_zh || '').trim() ||
    taskSourceLabel(boardTask?.source || boardTask?.source_channel)
  const roleName = String(boardTask?.assigned_role || '').trim()
  const resolveCodeZh = useCallback(
    (rawCode: string) =>
      resolveEmployeeDisplayName(rawCode, {
        roles: roleDirectory,
        agents: agentDirectory,
      }),
    [roleDirectory, agentDirectory],
  )
  const assignee =
    String(boardTask?.assigned_to_zh || '').trim() ||
    agentCodeLabelZh(boardTask?.assigned_to, resolveCodeZh)
  const raisedBy =
    String(boardTask?.raised_by_zh || '').trim() ||
    agentCodeLabelZh(boardTask?.raised_by, resolveCodeZh)
  const updatedLabel = formatInfoRailTime(boardTask?.updated_at || pinnedLive?.updatedAt)
  const startedLabel = formatInfoRailTime(boardTask?.started_at)
  const completedLabel = formatInfoRailTime(boardTask?.completed_at)
  const risk =
    String(boardTask?.risk_level_zh || '').trim() ||
    riskLevelLabelZh(boardTask?.risk_level)
  const relatedTasks = useMemo(() => {
    // 聚焦任务若会话在跑，把列表里的 status 也抬成 executing，便于进「进行中」车道
    if (!isRunning && !busyOnThisSession) return sessionTaskList.items
    const fid = focusedId
    return sessionTaskList.items.map((t) => {
      const id = boardTaskId(t)
      if (fid && id === fid) {
        return {
          ...t,
          status: effectiveBoardTaskStatus(t.status, {
            isRunning: true,
            roleBusyOnSession: busyOnThisSession,
          }),
        }
      }
      return t
    })
  }, [sessionTaskList.items, isRunning, busyOnThisSession, focusedId])
  const relatedHead = sessionTaskList.scoped ? '本会话任务' : '岗位任务'
  const taskLanes = useMemo(() => groupBoardTasksByLane(relatedTasks), [relatedTasks])
  const pct =
    progress != null ? progress : taskDone ? 100 : working ? 8 : 0
  const buffering = working && !taskDone && pct < 100
  const failed = tone === 'failed'
  const cancelled = /cancel/.test(statusRaw)
  const progBarClass = [
    'tl-progbar',
    'tl-progbar--card',
    buffering ? 'is-live' : '',
    taskDone ? 'is-done' : '',
    failed ? 'is-failed' : '',
    cancelled ? 'is-muted' : '',
  ]
    .filter(Boolean)
    .join(' ')
  const pctLabel =
    progress != null
      ? `${progress}%`
      : working
        ? '进行中'
        : loading
          ? '…'
          : '—'

  // 备注草稿：切任务或远端 description 变化时回填（脏编辑中不覆盖）
  useEffect(() => {
    if (noteDirty) return
    setNoteDraft(String(boardTask?.description || '').trim())
  }, [focusedId, boardTask?.description, noteDirty])

  const saveNote = useCallback(async () => {
    const id = String(taskId || '').trim()
    if (!id || noteSaving) return
    setNoteSaving(true)
    try {
      const { api } = await import('../../lib/tauri-api.js')
      await api.updateTask(id, { description: noteDraft })
      setNoteDirty(false)
      setBoardTask((prev) =>
        prev && boardTaskId(prev) === id ? { ...prev, description: noteDraft } : prev,
      )
      setBoardTasks((prev) =>
        prev.map((t) => (boardTaskId(t) === id ? { ...t, description: noteDraft } : t)),
      )
      setBoardReloadNonce((n) => n + 1)
      toast('备注已保存', 'success')
    } catch (e) {
      toast(toUserFacingError((e as Error)?.message || e), 'error')
    } finally {
      setNoteSaving(false)
    }
  }, [taskId, noteDraft, noteSaving])

  // 会话无关联任务（新对话）：空态卡 + 仍可看岗位任务分组列表
  const noAssociatedTask = !boardTask && !pinnedLive && !busyRoundId && !isRunning

  const runningFocusId = working ? focusedId : ''
  const laneBlock =
    relatedTasks.length > 0 ? (
      <section className="react-chat-task-lanes" aria-label={relatedHead}>
        <TaskLaneList
          title="进行中"
          items={taskLanes.active}
          focusedId={focusedId}
          onSelect={setFocusTaskId}
          previewLimit={3}
          runningFocusId={runningFocusId}
        />
        <TaskLaneList
          title="待办"
          items={taskLanes.queued}
          focusedId={focusedId}
          onSelect={setFocusTaskId}
          previewLimit={3}
          runningFocusId={runningFocusId}
        />
        <TaskLaneList
          title="已处理"
          items={taskLanes.done}
          focusedId={focusedId}
          onSelect={setFocusTaskId}
          collapsed
          previewLimit={3}
        />
      </section>
    ) : null

  if (noAssociatedTask) {
    return (
      <div className="react-chat-current-task-pane is-compact">
        <section className="react-chat-current-task-card react-chat-current-task-card--empty" aria-label="当前任务">
          <div className="react-chat-current-task-kicker">
            <span>{taskKind}</span>
            <span className="react-chat-current-task-badge task-status-idle">空闲</span>
          </div>
          <h2 className="react-chat-current-task-title" title={title}>
            {title}
          </h2>
          <p className="react-chat-current-task-empty" role="status">
            {loading ? '加载中…' : '暂无关联任务'}
          </p>
        </section>
        {laneBlock}
      </div>
    )
  }

  // 元数据一律收进「更多」——摘要主区只留标题 / 进度 / 备注 / 列表
  const extraMetaItems = [
    { label: '任务状态', value: statusZh },
    ...(roleName ? [{ label: '指派岗位', value: roleName }] : []),
    ...(updatedLabel ? [{ label: '最近更新', value: updatedLabel }] : []),
    ...(sourceLabel ? [{ label: '来源', value: sourceLabel }] : []),
    { label: '岗位状态', value: roleStatus },
    ...(startedLabel ? [{ label: '开始时间', value: startedLabel }] : []),
    ...(completedLabel ? [{ label: '完成时间', value: completedLabel }] : []),
    ...(assignee && assignee !== roleName ? [{ label: '执行人', value: assignee }] : []),
    ...(raisedBy ? [{ label: '提起人', value: raisedBy }] : []),
    ...(risk ? [{ label: '风险等级', value: risk }] : []),
    ...(roundClock && !busyHint ? [{ label: '值班时间', value: roundClock }] : []),
  ]
  const hasExtraMeta = extraMetaItems.length > 0
  const showProgress = working || (progress != null && progress > 0 && progress < 100)

  return (
    <div className="react-chat-current-task-pane is-compact">
      <section
        className={`react-chat-current-task-card${working ? ' is-working' : ''}`}
        aria-label="当前任务"
      >
        <div className="react-chat-current-task-kicker">
          <span className="react-chat-current-task-kind">{taskKind}</span>
          <span
            className={`react-chat-current-task-badge task-status-${tone}`}
          >
            {working && tone === 'progress' ? '执行中' : statusZh}
          </span>
        </div>

        <h2 className="react-chat-current-task-title" title={title}>
          {title}
        </h2>

        {showProgress ? (
        <div className="react-chat-current-task-progress-block">
          <div
            className={progBarClass}
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={progress ?? undefined}
            aria-label={`进度 ${pctLabel}`}
          >
            <div className="tl-progbar__track">
              <div
                className={`tl-progbar__fill${buffering ? ' is-buffering' : ''}`}
                style={{ width: `${pct}%` }}
              />
            </div>
            <span className="tl-progbar__pct">{pctLabel}</span>
          </div>
        </div>
        ) : null}

        {taskId ? (
          <div className="react-chat-current-task-note">
            <input
              id={`task-note-${taskId}`}
              className="react-chat-current-task-note-input"
              type="text"
              value={noteDraft}
              placeholder="备注…"
              disabled={noteSaving}
              aria-label="任务备注"
              onChange={(e) => {
                setNoteDraft(e.target.value)
                setNoteDirty(true)
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && noteDirty && !noteSaving) {
                  e.preventDefault()
                  void saveNote()
                }
              }}
            />
            <button
              type="button"
              className="react-chat-current-task-note-save"
              disabled={!noteDirty || noteSaving}
              onClick={() => void saveNote()}
            >
              {noteSaving ? '…' : '存'}
            </button>
          </div>
        ) : null}

        {summary && summary !== desc && summary !== title ? (
          <div className={`react-chat-current-task-body${showTaskDetail ? ' is-expanded' : ''}`}>
            <p className="react-chat-current-task-summary" title={summary}>
              {summary}
            </p>
          </div>
        ) : null}

        {summary && summary !== desc && summary !== title ? (
          <button
            type="button"
            className="react-chat-current-task-expand"
            onClick={() => setShowTaskDetail((v) => !v)}
          >
            {showTaskDetail ? '收起结果' : '查看结果'}
          </button>
        ) : null}
      </section>

      {pendingApprovals > 0 ? (
        <div className="react-chat-task-stats-row" aria-label="工作概览">
          <span className="react-chat-task-stat-chip is-warn">
            <strong>{pendingApprovals}</strong>
            <em>待审批</em>
          </span>
        </div>
      ) : null}

      {laneBlock}

      {hasExtraMeta ? (
        <div className="react-chat-task-detail-fold">
          <button
            type="button"
            className="react-chat-task-detail-toggle"
            aria-expanded={showMoreInfo}
            onClick={() => setShowMoreInfo((v) => !v)}
          >
            <span className="react-chat-task-detail-toggle-icon" aria-hidden>›</span>
            {showMoreInfo ? '收起更多' : '更多信息'}
          </button>

          {showMoreInfo ? (
            <div className="react-chat-task-detail-body">
              <div className="react-chat-task-meta-grid is-dense">
                {extraMetaItems.map((item) => (
                  <div key={item.label} className="react-chat-task-meta-item">
                    <span className="react-chat-task-meta-label">{item.label}</span>
                    <span className="react-chat-task-meta-value" title={item.value}>
                      {item.value}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      {busyHint ? (
        <div className="react-chat-current-task-notice" role="status">
          {busyHint}
          {roundClock ? ` · ${roundClock}` : ''}
        </div>
      ) : null}

      {hasTechDetails ? (
        <div className="react-chat-current-task-tech">
          <button
            type="button"
            className="react-chat-current-task-tech-toggle"
            aria-expanded={showTechDetails}
            onClick={() => setShowTechDetails((v) => !v)}
          >
            {showTechDetails ? '收起技术信息' : '技术信息'}
          </button>
          {showTechDetails ? (
            <div className="react-chat-current-task-tech-body">
              {taskId ? (
                <Row label="任务 ID" value={shortenTaskId(taskId)} title={taskId} />
              ) : null}
              {busyRoundId ? (
                <Row label="轮次 ID" value={shortenTaskId(busyRoundId)} title={busyRoundId} />
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

/** 员工摘要：自动巡检频率查看 / 预设调整 */
function EmployeeScheduleCard({
  employeeInfo,
  agentCode,
  onSaved,
}: {
  employeeInfo?: EmployeeRailInfo | null
  agentCode: string
  onSaved?: () => void
}) {
  const code = String(employeeInfo?.agentCode || agentCode || '').trim()
  const [adjustOpen, setAdjustOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const status = String(employeeInfo?.status || '').trim().toLowerCase()
  const paused = status === 'paused' || status === 'draft'
  const suspended = Boolean(employeeInfo?.autoPatrolSuspended)
  const scheduleRole = {
    heartbeat_schedule: employeeInfo?.heartbeatSchedule || '',
    schedule_summary: employeeInfo?.scheduleSummary || '',
  }
  const currentCron = roleScheduleExpr({
    ...scheduleRole,
    auto_patrol_suspended: suspended,
  })
  const scheduleOff = currentCron === 'off' || suspended
  const freqLabel = scheduleOff
    ? '关闭巡检'
    : String(employeeInfo?.scheduleSummary || '').trim() ||
      roleScheduleSummary(scheduleRole) ||
      cronToPlainZh(currentCron) ||
      '未设周期'
  const nextIso = scheduleOff ? '' : String(employeeInfo?.nextHeartbeatAt || '').trim()
  const nextAbs = formatInfoRailTime(nextIso)
  const nextRel = formatRelativeHeartbeat(nextIso)
  const warnText = paused
    ? status === 'draft'
      ? '草稿未确认，不会自动巡检'
      : '已停用，不会自动巡检'
    : scheduleOff
      ? '可在线对话 / 派活，不定时巡检'
      : ''

  const applyCron = useCallback(
    async (cron: string) => {
      if (!code || saving) return
      const next = String(cron || '').trim()
      if (!next) {
        setAdjustOpen(false)
        return
      }
      const nextOff = next === 'off'
      const curOff = currentCron === 'off' || suspended
      if (nextOff === curOff && (nextOff || next === currentCron)) {
        setAdjustOpen(false)
        return
      }
      setSaving(true)
      try {
        const { api } = await import('../../lib/tauri-api.js')
        await api.proactiveUpdateRole(code, { heartbeat_schedule: next })
        toast(nextOff ? '已关闭定时巡检' : '自动巡检时间已更新', 'success')
        setAdjustOpen(false)
        onSaved?.()
      } catch (e) {
        toast(toUserFacingError((e as Error)?.message || e), 'error')
      } finally {
        setSaving(false)
      }
    },
    [code, saving, currentCron, suspended, onSaved],
  )

  if (!code) return null

  const lineTitle = [freqLabel, nextRel || nextAbs || '', warnText].filter(Boolean).join(' · ')

  return (
    <section
      className={`react-chat-employee-schedule${warnText ? ' is-warn' : ''}`}
      aria-label="自动巡检时间"
    >
      <div className="react-chat-employee-schedule-head">
        <div className="react-chat-employee-schedule-main" title={lineTitle}>
          <span className="react-chat-employee-schedule-kicker">巡检</span>
          <span className="react-chat-employee-schedule-freq">{freqLabel}</span>
          {(nextRel || nextAbs) ? (
            <span className="react-chat-employee-schedule-next">
              · {nextRel || nextAbs}
            </span>
          ) : null}
          {warnText ? (
            <span className="react-chat-employee-schedule-warn" role="status">
              · {warnText}
            </span>
          ) : null}
        </div>
        <button
          type="button"
          className="react-chat-employee-schedule-adjust"
          aria-expanded={adjustOpen}
          disabled={saving}
          onClick={() => setAdjustOpen((v) => !v)}
        >
          {adjustOpen ? '收起' : '改'}
        </button>
      </div>
      {adjustOpen ? (
        <div className="react-chat-employee-schedule-presets" role="group" aria-label="常用频率">
          {DUTY_SCHEDULE_PRESETS.map((p) => {
            const on =
              p.cron === 'off' ? scheduleOff : !scheduleOff && p.cron === currentCron
            return (
              <button
                key={p.cron || p.label}
                type="button"
                className={`react-chat-employee-schedule-chip${on ? ' is-on' : ''}`}
                disabled={saving}
                onClick={() => void applyCron(p.cron)}
              >
                {p.label}
              </button>
            )
          })}
        </div>
      ) : null}
    </section>
  )
}

/** 员工对话身份卡 —— 状态面板「员工」Tab 复用（职责已并入系统提示词，不再单独展示） */
export function EmployeePane({
  employeeInfo,
  sessionTitle: _sessionTitle,
  isRunning,
  agentLabel,
  modelLabel,
  agentCode,
  agentDescription,
  agent,
  skillNames,
  toolNames,
  mcpServers,
  knowledgeVaultIds,
  onPatchCapabilities,
  capabilityBusy,
  modelName,
  contextUsage,
  tokenTotals,
  onManualCompact,
  manualCompactDisabled,
  onEditAgent,
  onAssetQuickAction,
  assetQuickBusy = false,
  modelSupportsThinking = null,
  onRolePrefsSaved,
  onMemoryEnabledChange,
  sessionKey = '',
  roleReloadToken = 0,
}: {
  employeeInfo?: EmployeeRailInfo | null
  sessionTitle: string
  isRunning: boolean
  agentLabel: string
  modelLabel: string
  agentCode?: string
  agentDescription?: string
  agent?: AgentAvatarAgent | null
  skillNames: string[]
  toolNames?: string[] | null
  mcpServers?: string[] | null
  knowledgeVaultIds?: string[]
  onPatchCapabilities?: (patch: AgentCapabilityPatch) => Promise<void>
  capabilityBusy?: boolean
  modelName?: string
  contextUsage?: ContextUsageSnapshot | null
  tokenTotals?: TokenTotals | null
  onManualCompact?: () => void
  manualCompactDisabled?: boolean
  onEditAgent?: () => void
  onAssetQuickAction?: (kind: 'episode' | 'craft' | 'journal') => void
  assetQuickBusy?: boolean
  modelSupportsThinking?: boolean | null
  onRolePrefsSaved?: () => void
  onMemoryEnabledChange?: (on: boolean) => void
  sessionKey?: string
  /** 外部刷新时重拉 SOUL / 系统提示词 */
  roleReloadToken?: number
}) {
  const code = String(employeeInfo?.agentCode || agentCode || '').trim()
  // 详见 evopanel/src/react/lib/employee-display.ts —— 优先 role_name,降级 agent_name,
  // 绝不显示「未命名岗位」字面量;空时让 UI 自己决定用 code 或「智能体员工」。
  const roleName =
    resolveEmployeeDisplayName(code, {
      roles: [
        {
          agent_code: code,
          role_name: employeeInfo?.roleName,
          agent_name: undefined,
        },
      ],
      agentNameHint: agentLabel,
    }) || code
  const employeeName = String(agentLabel || '').trim() || code || 'BOT'
  const department = String(employeeInfo?.department || '').trim()
  // 接口未填描述时会兜底 `员工：<显示名>`——顶部已有名字，摘要里再念一遍是噪音
  const rawBio = String(agentDescription || '').trim()
  const bio =
    rawBio &&
    !roleDescIsNameEcho(rawBio, {
      role_name: employeeInfo?.roleName || roleName,
      agent_name: employeeName,
      agent_code: code,
    })
      ? rawBio
      : ''
  const roleModel = String(employeeInfo?.modelName || '').trim()
  // 岗位专属模型优先；未配则显示当前会话/智能体默认模型
  const modelText = String(roleModel || modelLabel || modelName || '').trim()
  const kbIds = Array.isArray(employeeInfo?.knowledgeVaultIds)
    ? employeeInfo!.knowledgeVaultIds!
    : knowledgeVaultIds || []
  // 岗位名与标题相同时只留部门；都空则不占一行
  const metaLine = department
    ? roleName && roleName !== employeeName
      ? `${department} · ${roleName}`
      : department
    : roleName && roleName !== employeeName
      ? roleName
      : ''

  return (
    <div className="react-chat-agent-pane react-chat-employee-pane">
      <header className="react-chat-agent-profile">
        <div
          className={`react-chat-agent-profile-top${onEditAgent ? ' is-editable' : ''}`}
          role={onEditAgent ? 'button' : undefined}
          tabIndex={onEditAgent ? 0 : undefined}
          title={onEditAgent ? '点击编辑此员工' : undefined}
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
          <div className="react-chat-agent-profile-portrait">
            <AgentAvatar
              agent={agent}
              agentCode={code || undefined}
              size={44}
              className="react-chat-agent-profile-avatar"
              title={employeeName}
            />
            <span
              className={`react-chat-agent-profile-live${isRunning ? ' is-online' : ' is-online'}`}
              title={isRunning ? '执行中' : '在线'}
              aria-hidden
            />
          </div>
          <div className="react-chat-agent-profile-main">
            <div className="react-chat-agent-profile-name-row">
              <h2 className="react-chat-agent-profile-name" title={employeeName}>
                {employeeName}
              </h2>
              {onEditAgent ? (
                <button
                  type="button"
                  className="react-chat-agent-edit-btn"
                  onClick={(e) => {
                    e.stopPropagation()
                    onEditAgent()
                  }}
                  aria-label="点击编辑此员工"
                  title="点击编辑此员工"
                >
                  <Pencil size={14} strokeWidth={1.75} aria-hidden />
                </button>
              ) : null}
            </div>
            {metaLine ? (
              <div className="react-chat-agent-profile-meta" title={metaLine}>
                {metaLine}
              </div>
            ) : null}
            {modelText ? (
              <div className="react-chat-agent-profile-meta" title={modelText}>
                {modelText}
              </div>
            ) : null}
          </div>
        </div>
        {bio ? (
          <p className="react-chat-agent-profile-bio" title={bio}>
            {bio}
          </p>
        ) : null}
      </header>

      <EmployeeScheduleCard
        employeeInfo={employeeInfo}
        agentCode={code}
        onSaved={onRolePrefsSaved}
      />

      <AgentRolePrefs
        agentCode={code}
        roleCode={code}
        sessionKey={sessionKey}
        isEmployee
        thinkingEnabled={employeeInfo?.thinkingEnabled}
        memoryEnabled={employeeInfo?.memoryEnabled}
        modelSupportsThinking={modelSupportsThinking}
        onMemoryEnabledChange={onMemoryEnabledChange}
        onRolePrefsSaved={onRolePrefsSaved}
        reloadToken={roleReloadToken}
      />

      <AgentCapabilityTabs
        skillNames={skillNames}
        toolNames={toolNames}
        mcpServers={mcpServers}
        knowledgeVaultIds={kbIds}
        modelName={String(modelName || roleModel || modelLabel || '').trim()}
        editable={Boolean(onPatchCapabilities && code)}
        busy={capabilityBusy}
        onPatch={onPatchCapabilities}
      />

      {onAssetQuickAction ? (
        <AssetQuickActions
          onAction={onAssetQuickAction}
          busy={assetQuickBusy}
          // 固定 employee：码未到时 pending，禁止回落「我」串台
          entityType="employee"
          entityId={code || null}
        />
      ) : null}
    </div>
  )
}

function deptMemberOnDuty(p: { status?: string; busy?: boolean }): boolean {
  if (p.busy) return true
  const st = String(p.status || 'active').trim().toLowerCase()
  return !st || st === 'active'
}

function deptMemberDutyLabel(p: { status?: string; busy?: boolean }): string {
  if (p.busy) return '执行中'
  return deptMemberOnDuty(p) ? '已启用' : '已停用'
}

/**
 * 部门群聊摘要：「群聊」Tab = 部门名 + 成员名单。
 * 单击 → 成员信息卡；「实时过程」/双击/点「回复中」→ 右栏过程。
 */
export function DeptGroupPane({ sessionKey }: { sessionKey: string }) {
  const deptId = useMemo(() => deptIdFromSessionKey(sessionKey), [sessionKey])
  const [meta, setMeta] = useState<DeptChatMeta | null>(() =>
    deptId ? getDeptChatMeta(deptId) : null,
  )
  const [liveMap, setLiveMap] = useState<DeptGroupLiveMap>(() =>
    deptId ? getDeptGroupLiveMap(deptId) : {},
  )
  const [liveActivity, setLiveActivity] = useState<DeptGroupLiveActivityMap>(() =>
    deptId ? getDeptGroupLiveActivity(deptId) : {},
  )
  const [selectedCode, setSelectedCode] = useState('')

  useEffect(() => {
    if (!deptId) {
      setMeta(null)
      return
    }
    setMeta(getDeptChatMeta(deptId))
    return subscribeDeptChatMeta(() => {
      setMeta(getDeptChatMeta(deptId))
    })
  }, [deptId])

  useEffect(() => {
    if (!deptId) {
      setLiveMap({})
      setLiveActivity({})
      return
    }
    setLiveMap(getDeptGroupLiveMap(deptId))
    setLiveActivity(getDeptGroupLiveActivity(deptId))
    return subscribeDeptGroupLive(() => {
      setLiveMap(getDeptGroupLiveMap(deptId))
      setLiveActivity(getDeptGroupLiveActivity(deptId))
    })
  }, [deptId])

  useEffect(() => {
    setSelectedCode('')
  }, [deptId])

  const members = meta?.members || []
  const deptName = String(meta?.name || '').trim() || '部门群聊'
  const headCode = String(meta?.head_agent_code || '').trim()
  const roster = useMemo(
    () =>
      withDeptGroupSteward(
        members.map((m) => ({
          agent_code: String(m.agent_code || '').trim(),
          role_name: String(m.role_name || '').trim() || String(m.agent_code || '').trim(),
          department: m.department,
          reports_to: m.reports_to,
          status: m.status || 'active',
          busy: !!m.busy,
        })),
        deptName,
      ),
    [members, deptName],
  )

  const selected = useMemo(
    () => roster.find((m) => m.agent_code === selectedCode) || null,
    [roster, selectedCode],
  )
  const selectedPhase: DeptMemberLivePhase = selectedCode
    ? liveMap[selectedCode] || getDeptMemberLivePhase(deptId, selectedCode)
    : 'idle'

  const openProcess = (code: string, roleName: string, busy = false) => {
    const agentCode = String(code || '').trim()
    if (!agentCode) return
    const name = String(roleName || '').trim() || agentCode
    const ownerSk = String(sessionKey || '').trim() || deptChatSessionKey(deptId)
    void (async () => {
      const ensured = await ensureDeptMemberWorkSessionKey(deptId, agentCode, {
        maybeRollover: false,
      })
      const employeeSk =
        ensured.sessionKey || deptMemberWorkSessionKey(deptId, agentCode)
      const m = await import('../../lib/right-stage/open-employee-process-stage.js')
      m.openEmployeeProcessInRightStage(
        {
          taskId: `live:${agentCode}`,
          agentCode,
          roleName: name,
          title: name,
          busy,
          employeeSessionKey: employeeSk || undefined,
        },
        {
          sessionKey: ownerSk || undefined,
          layout: 'wide',
          // 用户点按钮：清收起锁，否则新会话默认折叠时签被无声丢弃、面板不展开
          forceExpand: true,
        },
      )
    })()
  }

  const memberStateLabel = (
    code: string,
    opts: { isSteward: boolean; onDuty: boolean; metaBusy?: boolean },
  ) => {
    const phase = liveMap[code] || 'idle'
    const live = deptMemberLiveLabel(phase)
    if (live) return live
    if (opts.metaBusy) return '忙碌'
    if (opts.isSteward) return '群管家'
    return opts.onDuty ? '已启用' : '已停用'
  }

  return (
    <div className="react-chat-agent-pane react-chat-dept-pane">
      <header className="react-chat-dept-pane-head">
        <h2 className="react-chat-dept-pane-title" title={deptName}>
          {deptName}
        </h2>
        <span className="react-chat-dept-pane-count">{roster.length} 人</span>
        {meta ? (
          <button
            type="button"
            className="react-chat-dept-pane-edit"
            title="编辑部门"
            aria-label={`编辑 ${deptName}`}
            onClick={() => {
              void import('../../lib/proactive-dept-edit.js').then(({ showEditDeptModal }) => {
                void showEditDeptModal(meta)
              })
            }}
          >
            <Pencil size={14} strokeWidth={1.75} aria-hidden />
          </button>
        ) : null}
      </header>
      {(() => {
        const live = roster.filter((m) => {
          const code = String(m.agent_code || '').trim()
          const phase = liveMap[code] || 'idle'
          return phase === 'running' || phase === 'queued'
        })
        if (!live.length) return null
        return (
          <div className="react-chat-dept-pane-livebar" aria-label="本轮待回复">
            <span className="react-chat-dept-pane-livebar-label">本轮待回复</span>
            {live.map((m) => {
              const code = String(m.agent_code || '').trim()
              const phase = liveMap[code] || 'idle'
              const act = String(liveActivity[code] || '').trim()
              return (
                <button
                  key={code}
                  type="button"
                  className={`react-chat-dept-pane-livechip is-${phase}`}
                  onClick={() => openProcess(code, m.role_name, true)}
                  title={act || undefined}
                >
                  {m.role_name}
                  <em>回复中</em>
                  {phase === 'running' && act && !/^回复中/.test(act) ? (
                    <span className="react-chat-dept-pane-livechip-act">{act}</span>
                  ) : null}
                </button>
              )
            })}
          </div>
        )
      })()}
      <p className="react-chat-dept-pane-hint">
        单击看信息；双击或「实时过程」看对话；群里 @ 点名派活。上方「回复中」会同步到群气泡实时行。
      </p>
      <ul className="react-chat-dept-pane-roster" role="list" aria-label="群成员">
        {roster.map((m) => {
          const code = String(m.agent_code || '').trim()
          if (!code) return null
          const name = String(m.role_name || '').trim() || code
          const isSteward = isDeptGroupStewardCode(code)
          const onDuty = isSteward ? true : deptMemberOnDuty(m)
          const phase = liveMap[code] || 'idle'
          const liveBusy = phase === 'running' || phase === 'queued'
          const state = memberStateLabel(code, {
            isSteward,
            onDuty,
            metaBusy: !!m.busy,
          })
          const isHead = !isSteward && headCode && headCode === code
          const selectedRow = selectedCode === code
          return (
            <li key={code}>
              <button
                type="button"
                className={`react-chat-dept-pane-row${liveBusy || m.busy ? ' is-busy' : ''}${
                  onDuty ? ' is-on-duty' : ' is-off-duty'
                }${isSteward ? ' is-steward' : ''}${selectedRow ? ' is-selected' : ''}${
                  phase === 'running' ? ' is-live-running' : ''
                }`}
                onClick={() => setSelectedCode(code)}
                onDoubleClick={() => openProcess(code, name, liveBusy)}
                onContextMenu={(e) => {
                  e.preventDefault()
                  e.stopPropagation()
                  requestDeptGroupInsertMention({
                    deptId,
                    agentCode: code,
                    roleName: name,
                  })
                }}
                title={`${name} · ${state} · 右键 @点名`}
              >
                <span className="react-chat-dept-pane-avatar" aria-hidden>
                  <EmployeeStageAvatar
                    agentCode={code}
                    title={name}
                    size={28}
                    busy={liveBusy || !!m.busy}
                  />
                  <span
                    className={`react-chat-dept-pane-dot${
                      liveBusy || m.busy ? ' is-busy' : onDuty ? ' is-on' : ''
                    }${phase === 'running' ? ' is-running' : ''}`}
                  />
                </span>
                <span className="react-chat-dept-pane-meta">
                  <span className="react-chat-dept-pane-name">
                    {name}
                    {isSteward ? (
                      <span className="react-chat-dept-pane-head-tag">群管家</span>
                    ) : isHead ? (
                      <span className="react-chat-dept-pane-head-tag">负责人</span>
                    ) : null}
                  </span>
                  <span
                    className={`react-chat-dept-pane-state${liveBusy ? ' is-live' : ''}`}
                    title={
                      liveBusy
                        ? String(liveActivity[code] || '').trim() ||
                          '双击成员或下方「实时过程」查看对话'
                        : undefined
                    }
                  >
                    {(() => {
                      const actLine = String(liveActivity[code] || '').trim()
                      if (phase === 'running' && actLine && !/^回复中/.test(actLine)) {
                        return actLine
                      }
                      return state
                    })()}
                  </span>
                </span>
              </button>
            </li>
          )
        })}
      </ul>
      {!roster.length ? (
        <p className="react-chat-dept-pane-empty">暂无成员</p>
      ) : null}

      {selected ? (
        <div className="react-chat-dept-pane-card" aria-label={`${selected.role_name} 信息`}>
          <div className="react-chat-dept-pane-card-head">
            <EmployeeStageAvatar
              agentCode={selected.agent_code}
              title={selected.role_name}
              size={40}
              busy={selectedPhase === 'running' || selectedPhase === 'queued' || !!selected.busy}
            />
            <div className="react-chat-dept-pane-card-titles">
              <div className="react-chat-dept-pane-card-name">
                {selected.role_name}
                {isDeptGroupStewardCode(selected.agent_code) ? (
                  <span className="react-chat-dept-pane-head-tag">群管家</span>
                ) : headCode && headCode === selected.agent_code ? (
                  <span className="react-chat-dept-pane-head-tag">负责人</span>
                ) : null}
              </div>
              <div
                className={`react-chat-dept-pane-card-state${
                  selectedPhase !== 'idle' ? ' is-live' : ''
                }`}
              >
                {memberStateLabel(selected.agent_code, {
                  isSteward: isDeptGroupStewardCode(selected.agent_code),
                  onDuty: isDeptGroupStewardCode(selected.agent_code)
                    ? true
                    : deptMemberOnDuty(selected),
                  metaBusy: !!selected.busy,
                })}
                {selected.department ? (
                  <span className="react-chat-dept-pane-card-dept">{selected.department}</span>
                ) : null}
              </div>
            </div>
          </div>
          {selected.reports_to ? (
            <p className="react-chat-dept-pane-card-line">汇报：{selected.reports_to}</p>
          ) : null}
          <div className="react-chat-dept-pane-card-actions">
            <button
              type="button"
              className="react-chat-dept-pane-card-btn"
              onClick={() =>
                openProcess(
                  selected.agent_code,
                  selected.role_name,
                  selectedPhase !== 'idle',
                )
              }
            >
              {selectedPhase === 'running' || selectedPhase === 'queued'
                ? '查看实时过程'
                : '实时过程'}
            </button>
            <button
              type="button"
              className="react-chat-dept-pane-card-btn"
              onClick={() =>
                requestDeptGroupInsertMention({
                  deptId,
                  agentCode: selected.agent_code,
                  roleName: selected.role_name,
                })
              }
            >
              @点名
            </button>
            {!isDeptGroupStewardCode(selected.agent_code) ? (
              <button
                type="button"
                className="react-chat-dept-pane-card-btn"
                onClick={() => {
                  const code = String(selected.agent_code || '').trim()
                  if (!code) return
                  const name = String(selected.role_name || '').trim() || code
                  const ownerSk =
                    String(sessionKey || '').trim() || deptChatSessionKey(deptId)
                  openShellPageInRightStage(
                    {
                      path: `/proactive/${encodeURIComponent(code)}`,
                      mountId: 'employees.detail',
                      title: name,
                      entityLabel: name,
                      agentCode: code,
                      layout: 'wide',
                    },
                    { sessionKey: ownerSk || undefined, layout: 'wide', forceExpand: true },
                  )
                }}
              >
                查看资料
              </button>
            ) : null}
          </div>
          <DeptGroupVoiceSettings
            agentCode={selected.agent_code}
            roleName={selected.role_name}
          />
        </div>
      ) : null}
    </div>
  )
}

function RunPane({ isRunning }: { isRunning: boolean }) {
  return (
    <>
      <Row label="运行状态" value={isRunning ? 'Running' : '已结束'} />
      <EmptyHint>完整 Tool / Debug 信息可在详细运行中查看</EmptyHint>
    </>
  )
}

function tabTitle(tab: InfoRailTab, isEmployee: boolean): string {
  if (tab === 'artifacts') return '产物'
  if (tab === 'platform') return '平台'
  if (tab === 'debug') return '调试'
  if (tab === 'context') return '上下文'
  if (tab === 'agent') return 'Agent'
  if (tab === 'employee') return 'BOT'
  if (tab === 'task') return isEmployee ? '任务' : '产物'
  if (tab === 'run') return '运行'
  return '详情'
}

function ChatWorkspaceInfoRailInner({
  tab,
  isEmployeeSession = false,
  sessionTitle,
  isRunning,
  contextUsage,
  tokenTotals,
  agentLabel,
  modelLabel,
  agentCode,
  agentDescription,
  agent,
  skillCount: _skillCount = 0,
  toolCount: _toolCount = 0,
  skillNames = [],
  toolNames = null,
  mcpServers = null,
  knowledgeVaultIds = [],
  onPatchCapabilities,
  capabilityBusy = false,
  modelName,
  artifacts = [],
  recentArtifacts = [],
  artifactFocusId = '',
  platformEntries = [],
  recentPlatformEntries = [],
  platformFocusEntryId = '',
  onOpenArtifact,
  onRevealArtifact,
  onTabChange,
  onSwitchAgent,
  onEditAgent,
  onManualCompact,
  manualCompactDisabled,
  onClose,
  onAssetQuickAction,
  assetQuickBusy = false,
  employeeInfo = null,
  sessionKey = '',
  liveTask = null,
  obsEnabled = false,
  threadId = '',
}: Props) {
  // 普通对话：旧 context / 员工专用 tab 归到 Agent，避免切会话后仍停在 task 触发 proactive 轮询
  const effectiveTab: InfoRailTab = !isEmployeeSession
    ? tab === 'context' || tab === 'employee' || tab === 'task' || tab === 'run'
      ? 'agent'
      : tab
    : tab === 'context'
      ? 'task'
      : tab
  // 员工：员工 tab 最左、任务紧挨其右；平台一律置后
  const tabs: InfoRailTab[] = isEmployeeSession
    ? [
        'employee',
        'task',
        'artifacts',
        'run',
        ...(obsEnabled ? (['debug'] as InfoRailTab[]) : []),
        'platform',
      ]
    : [
        'agent',
        'artifacts',
        ...(obsEnabled ? (['debug'] as InfoRailTab[]) : []),
        'platform',
      ]

  let body: ReactNode = null
  if (effectiveTab === 'artifacts')
    body = (
      <ArtifactsPane
        items={artifacts}
        recentItems={recentArtifacts}
        focusArtifactId={artifactFocusId}
        onOpenArtifact={onOpenArtifact}
        onRevealArtifact={onRevealArtifact}
      />
    )
  else if (effectiveTab === 'platform')
    body = (
      <PlatformRunTable
        entries={normalizePlatformRunEntries(platformEntries)}
        recentEntries={normalizePlatformRunEntries(recentPlatformEntries)}
        focusEntryId={platformFocusEntryId}
        emptyText="本次对话暂无平台操作。创建待办、修改设置等成功后会出现在这里。"
      />
    )
  else if (effectiveTab === 'debug' && obsEnabled)
    body = <SessionDebugPane threadId={threadId} isRunning={isRunning} />
  else if (effectiveTab === 'agent')
    body = (
      <AgentPane
        agentLabel={agentLabel}
        modelLabel={modelLabel}
        modelName={modelName}
        agentCode={agentCode}
        agentDescription={agentDescription}
        agent={agent}
        skillNames={skillNames}
        toolNames={toolNames}
        mcpServers={mcpServers}
        knowledgeVaultIds={knowledgeVaultIds}
        onSwitchAgent={onSwitchAgent}
        onEditAgent={onEditAgent}
        onPatchCapabilities={onPatchCapabilities}
        capabilityBusy={capabilityBusy}
        contextUsage={contextUsage}
        tokenTotals={tokenTotals}
        onManualCompact={onManualCompact}
        manualCompactDisabled={manualCompactDisabled}
        onAssetQuickAction={onAssetQuickAction}
        assetQuickBusy={assetQuickBusy}
      />
    )
  else if (effectiveTab === 'employee')
    body = (
      <EmployeePane
        employeeInfo={employeeInfo}
        sessionTitle={sessionTitle}
        isRunning={isRunning}
        agentLabel={agentLabel}
        modelLabel={modelLabel}
        agentCode={agentCode}
        agentDescription={agentDescription}
        agent={agent}
        skillNames={skillNames}
        toolNames={toolNames}
        mcpServers={mcpServers}
        knowledgeVaultIds={knowledgeVaultIds}
        onPatchCapabilities={onPatchCapabilities}
        capabilityBusy={capabilityBusy}
        modelName={modelName}
        contextUsage={contextUsage}
        tokenTotals={tokenTotals}
        onManualCompact={onManualCompact}
        manualCompactDisabled={manualCompactDisabled}
        onEditAgent={onEditAgent}
        onAssetQuickAction={onAssetQuickAction}
        assetQuickBusy={assetQuickBusy}
      />
    )
  else if (effectiveTab === 'task')
    body = (
      <TaskPane
        key={String(sessionKey || agentCode || employeeInfo?.agentCode || 'task-pane')}
        sessionTitle={sessionTitle}
        isRunning={isRunning}
        tokenTotals={tokenTotals}
        agentCode={agentCode || employeeInfo?.agentCode}
        sessionKey={sessionKey}
        liveTask={liveTask}
      />
    )
  else if (effectiveTab === 'run') body = <RunPane isRunning={isRunning} />

  return (
    <aside
      className={`react-chat-info-rail${isEmployeeSession ? ' is-employee' : ' is-conversation'}`}
      role="complementary"
      aria-label={tabTitle(effectiveTab, isEmployeeSession)}
    >
      <header className="react-chat-info-rail-header">
        <div className="react-chat-info-rail-tabs" role="tablist">
          {tabs.map((t) => (
            <button
              key={t}
              type="button"
              role="tab"
              aria-selected={effectiveTab === t}
              className={`react-chat-info-rail-tab${effectiveTab === t ? ' is-active' : ''}`}
              onClick={() => onTabChange?.(t)}
            >
              {tabTitle(t, isEmployeeSession)}
            </button>
          ))}
        </div>
        {onClose ? (
          <button type="button" className="react-chat-info-rail-close" onClick={onClose} aria-label="关闭">
            ×
          </button>
        ) : null}
      </header>
      <div className="react-chat-info-rail-body">
        {effectiveTab === 'artifacts' ? (
          <div className="react-chat-info-rail-panel-title">
            {artifacts.length > 0 ? `产物 ${artifacts.length}` : '产物'}
          </div>
        ) : effectiveTab === 'platform' ? (
          <div className="react-chat-info-rail-panel-title">
            {platformEntries.length > 0 ? `平台 ${platformEntries.length}` : '平台'}
          </div>
        ) : effectiveTab === 'debug' ? (
          <div className="react-chat-info-rail-panel-title">调试</div>
        ) : effectiveTab === 'agent' || effectiveTab === 'employee' || effectiveTab === 'task' ? null : (
          <div className="react-chat-info-rail-panel-title">
            {tabTitle(effectiveTab, isEmployeeSession)}
          </div>
        )}
        {body}
      </div>
    </aside>
  )
}

export const ChatWorkspaceInfoRail = memo(ChatWorkspaceInfoRailInner)
