import type { Dispatch, SetStateAction } from 'react'
import { CHAT_MAIN_SESSION_KEY } from '../../../lib/chat-normalize.js'
import { isDeletedChatSessionKey } from '../../../lib/ws-client.js'
import { skTail, ssLog } from '../../../lib/session-list-debug.js'
import type { ChatSessionRow } from '../../chat-types.js'
import { isBackendRunActive } from '../session-execution/queries.js'
import { isTurnBusy, getSessionRuntime } from '../session-runtime-store.js'
import { isTerminalRunStatus } from '../session-reattach.js'
import { isSessionRecoveryCooldownActive } from '../stream-reattach-cooldown.js'
import { STORAGE_SESSION_NAMES_KEY } from './constants.js'
import { getSessionNames, isPlaceholderSessionTitle, pickSessionRowTitle } from './display.js'
import { resolveMergedSessionPin } from './session-pin-pending.js'
import { isOrphanEmployeeSessionRow } from './employee-session-prune.js'
import { isDeptChatSessionKey } from '../dept-chat-session.js'
import {
  isProactiveSessionKey,
  proactiveAgentCodeFromSessionKey,
} from './workspace-groups.js'

export function isDefaultMainSessionKey(sessionKey: string | null | undefined): boolean {
  return String(sessionKey || '').trim() === CHAT_MAIN_SESSION_KEY
}

/** Usable as auto-restore target (not main, not dept group surface). */
function isRestorableSessionKey(sessionKey: string | null | undefined): boolean {
  const sk = String(sessionKey || '').trim()
  if (!sk || isDefaultMainSessionKey(sk) || isDeptChatSessionKey(sk)) return false
  return true
}

/**
 * 空选中时从 localStorage 决定恢复哪条会话。
 * 员工面：优先 ``last_employee`` / 侧栏 focused 岗位，避免 first-selectable
 * 落到同部门花名册第一个（负责人）。
 */
export function resolvePreferredSessionKeyFromStorage(
  mergedSessions: ChatSessionRow[] = [],
): string {
  let lastSelected = ''
  let lastEmployee = ''
  let surface = ''
  let focusedEmployee = ''
  try {
    lastSelected = String(localStorage.getItem('evopanel_last_selected_session') || '').trim()
    lastEmployee = String(localStorage.getItem('evopanel_last_employee_session') || '').trim()
    surface = String(localStorage.getItem('evopanel_last_chat_surface') || '').trim()
    focusedEmployee = String(localStorage.getItem('evopanel_shell_focused_employee') || '').trim()
  } catch {
    return ''
  }
  // 残缺 ``proactive:code``（无 :chat:suffix）不可恢复
  {
    const parts = lastEmployee.split(':')
    if (
      lastEmployee.startsWith('proactive:') &&
      !(parts.length >= 4 && String(parts[2] || '').toLowerCase() === 'chat')
    ) {
      lastEmployee = ''
    }
  }

  const byCode = (code: string): string => {
    const lc = String(code || '').trim().toLowerCase()
    if (!lc) return ''
    let best = ''
    let bestUpdated = -1
    for (const row of mergedSessions) {
      const sk = String(row?.sessionKey || '').trim()
      if (!isRestorableSessionKey(sk) || !isProactiveSessionKey(sk)) continue
      const rowCode = proactiveAgentCodeFromSessionKey(sk).toLowerCase()
      if (rowCode !== lc) continue
      const updated = Number(row?.updatedAt || 0)
      if (updated >= bestUpdated) {
        bestUpdated = updated
        best = sk
      }
    }
    return best
  }

  const empCode = isProactiveSessionKey(lastEmployee)
    ? proactiveAgentCodeFromSessionKey(lastEmployee)
    : ''
  const focusLc = focusedEmployee.toLowerCase()

  // 员工面：钉 last_employee；若侧栏「只看此人」与 last_employee 岗位不一致，
  // 以 focused 为准（防 first-selectable 只污染了 session 键、焦点码仍在）。
  if (surface === 'employee') {
    if (focusLc && empCode && focusLc !== empCode.toLowerCase()) {
      const hit = byCode(focusedEmployee)
      if (hit) return hit
      // 列表尚未就绪时不要退回可能被污染的 last_employee
    } else if (isRestorableSessionKey(lastEmployee)) {
      return lastEmployee
    }
    if (focusLc) {
      const hit = byCode(focusedEmployee)
      if (hit) return hit
    }
    if (isRestorableSessionKey(lastEmployee)) return lastEmployee
  }

  if (isRestorableSessionKey(lastSelected)) {
    // last_selected 与 last_employee 岗位不一致且表面是员工 → 信 last_employee
    if (
      surface === 'employee' &&
      isRestorableSessionKey(lastEmployee) &&
      isProactiveSessionKey(lastSelected) &&
      empCode
    ) {
      const a = proactiveAgentCodeFromSessionKey(lastSelected).toLowerCase()
      if (a && a !== empCode.toLowerCase()) return lastEmployee
    }
    return lastSelected
  }

  if (isRestorableSessionKey(lastEmployee)) return lastEmployee

  if (focusedEmployee) {
    const hit = byCode(focusedEmployee)
    if (hit) return hit
  }

  // last_employee 键已不在列表时，按岗位码找最近一条
  if (empCode) {
    const hit = byCode(empCode)
    if (hit) return hit
  }

  return ''
}

export function stripDefaultMainSessionRows(rows: ChatSessionRow[]): ChatSessionRow[] {
  return rows.filter((s) => !isDefaultMainSessionKey(s.sessionKey))
}

export function sessionCreatedMs(n: unknown): number {
  const v = typeof n === 'number' && !Number.isNaN(n) ? n : 0
  if (v <= 0) return 0
  if (v < 1e11) return v * 1000
  return v
}

export function dedupeSessionRows(rows: ChatSessionRow[]): ChatSessionRow[] {
  const seen = new Set<string>()
  const out: ChatSessionRow[] = []
  for (const s of rows) {
    const sk = String(s.sessionKey || '').trim()
    if (!sk || seen.has(sk)) continue
    seen.add(sk)
    out.push(s)
  }
  return out
}

/** 比较函数：置顶区 → pinOrder → 创建时间降序 → sessionKey */
export function compareSessionRows(a: ChatSessionRow, b: ChatSessionRow): number {
  const aPin = a.isPinned ? 1 : 0
  const bPin = b.isPinned ? 1 : 0
  if (aPin !== bPin) return bPin - aPin
  if (aPin && bPin) {
    const po = Number(a.pinOrder ?? 0) - Number(b.pinOrder ?? 0)
    if (po !== 0) return po
  }
  const dc = sessionCreatedMs(b.createdAt) - sessionCreatedMs(a.createdAt)
  if (dc !== 0) return dc
  const ka = String(a.sessionKey || '')
  const kb = String(b.sessionKey || '')
  return ka < kb ? -1 : ka > kb ? 1 : 0
}

/** 侧栏会话列表排序：置顶区 → 创建时间降序 */
export function sortSessionsForSidebar(rows: ChatSessionRow[]): ChatSessionRow[] {
  const sorted = dedupeSessionRows(stripDefaultMainSessionRows(rows))
  sorted.sort(compareSessionRows)
  return sorted
}

/** shell-aside 用：对已过滤的行排序（不去 default main） */
export function sortSessionRows<T extends { sessionKey?: string; isPinned?: boolean; pinOrder?: number; createdAt?: number }>(
  rows: T[],
): T[] {
  return [...dedupeSessionRows(rows as ChatSessionRow[])].sort(
    (a, b) => compareSessionRows(a as ChatSessionRow, b as ChatSessionRow),
  ) as T[]
}

function mergePermissionFieldsIntoContext(
  row: ChatSessionRow & { key?: string },
  baseCtx: Record<string, unknown> | undefined,
): Record<string, unknown> {
  const ctx: Record<string, unknown> =
    baseCtx && typeof baseCtx === 'object' ? { ...baseCtx } : {}
  const r = row as unknown as Record<string, unknown>
  if (Object.prototype.hasOwnProperty.call(r, 'effectivePermissionPreset')) {
    const v = String(r.effectivePermissionPreset || '').trim()
    if (v) ctx.effective_permission_preset = v
    else delete ctx.effective_permission_preset
  }
  if (Object.prototype.hasOwnProperty.call(r, 'permissionPreset')) {
    const v = r.permissionPreset
    if (v != null && String(v).trim()) ctx.permission_preset = String(v).trim()
    else delete ctx.permission_preset
  }
  if (Object.prototype.hasOwnProperty.call(r, 'effectiveToolApprovalPolicy')) {
    const v = String(r.effectiveToolApprovalPolicy || '').trim()
    if (v) ctx.effective_tool_approval_policy = v
    else delete ctx.effective_tool_approval_policy
  }
  if (Object.prototype.hasOwnProperty.call(r, 'toolApprovalPolicy')) {
    const v = r.toolApprovalPolicy
    if (v != null && String(v).trim()) ctx.tool_approval_policy = String(v).trim()
    else delete ctx.tool_approval_policy
  }
  return ctx
}

export function sessionRowFromApi(
  row: ChatSessionRow & { key?: string },
  opts?: { bumpActivity?: boolean },
): ChatSessionRow {
  const sessionKey = String(row.sessionKey || row.key || '').trim()
  const now = Date.now()
  const bump = opts?.bumpActivity === true
  const rawCreatedAt = Number(row.createdAt) || 0
  const rawUpdatedAt = Number(row.updatedAt) || 0
  // Fallback chain: updatedAt -> createdAt -> now; createdAt -> updatedAt -> now
  // 避免后端返回 0 时所有会话都拿到同一个 Date.now()
  const createdAt = rawCreatedAt || rawUpdatedAt || now
  const updatedAt = bump ? now : (rawUpdatedAt || createdAt)
  return {
    sessionKey,
    threadId: row.threadId ?? null,
    title: String(row.title || '').trim() || '新对话',
    messageCount: Number(row.messageCount) || 0,
    updatedAt,
    lastActivity: bump ? now : Number(row.lastActivity) || updatedAt,
    createdAt,
    isPinned: !!row.isPinned,
    pinOrder: Number(row.pinOrder ?? 0),
    runStatus: row.runStatus,
    currentRunId: row.currentRunId,
    currentTurnStartedAt: row.currentTurnStartedAt,
    currentTurnEndedAt: row.currentTurnEndedAt,
    modelName:
      row.modelName ??
      (row.context && typeof row.context === 'object'
        ? String((row.context as { model_name?: string }).model_name || '').trim() || null
        : null),
    modelPinned:
      row.modelPinned ??
      (row.context && typeof row.context === 'object'
        ? ((row.context as { model_pinned?: boolean }).model_pinned ?? null)
        : null),
    sessionMode:
      row.sessionMode ??
      (row.context && typeof row.context === 'object'
        ? String((row.context as { session_mode?: string }).session_mode || '').trim() || null
        : null),
    memoryEnabled:
      row.memoryEnabled ??
      (row.context && typeof row.context === 'object'
        ? (row.context as { memory_enabled?: boolean }).memory_enabled
        : undefined),
    agentId: row.agentId ?? null,
    localWorkspaceRoot:
      row.localWorkspaceRoot ??
      (row.context && typeof row.context === 'object'
        ? String((row.context as { local_workspace_root?: string }).local_workspace_root || '').trim() || null
        : null),
    useVirtualPaths:
      row.useVirtualPaths ??
      (row.context && typeof row.context === 'object'
        ? !!(row.context as { use_virtual_paths?: boolean }).use_virtual_paths
        : undefined),
    context: mergePermissionFieldsIntoContext(row, row.context),
  }
}

/** 刷新列表时若当前草稿会话尚未出现在 API 结果中，补一条占位行 */
export function ensureSessionRowPresent(rows: ChatSessionRow[], sessionKey: string): ChatSessionRow[] {
  const cur = String(sessionKey || '').trim()
  const deduped = dedupeSessionRows(rows)
  if (!cur || deduped.some((s) => String(s.sessionKey || '') === cur)) return deduped
  const now = Date.now()
  return [
    ...deduped,
    {
      sessionKey: cur,
      title: '新对话',
      createdAt: now,
      updatedAt: now,
      lastActivity: now,
      messageCount: 0,
      isPinned: false,
    },
  ]
}

/** 新建会话成功后立刻写入侧栏列表 */
export function prependNewSessionToList(
  setter: Dispatch<SetStateAction<ChatSessionRow[]>>,
  row: ChatSessionRow & { key?: string },
) {
  const next = sessionRowFromApi(row, { bumpActivity: true })
  if (!next.sessionKey) return
  setter((prev) => {
    const rest = prev.filter((s) => String(s.sessionKey || '') !== next.sessionKey)
    return [next, ...rest]
  })
}

export function patchSessionTitleInRows(
  rows: ChatSessionRow[],
  sessionKey: string,
  title: string,
): ChatSessionRow[] {
  const sk = String(sessionKey || '').trim()
  const t = String(title || '').trim()
  if (!sk || !t) return rows
  let changed = false
  const next = rows.map((s) => {
    if (String(s.sessionKey || '').trim() !== sk) return s
    if (String(s.title || '').trim() === t) return s
    changed = true
    return { ...s, title: t }
  })
  return changed ? next : rows
}

export function patchSessionPinInRows(
  rows: ChatSessionRow[],
  sessionKey: string,
  pinned: boolean,
): ChatSessionRow[] {
  const sk = String(sessionKey || '').trim()
  if (!sk) return rows
  let changed = false
  const next = rows.map((s) => {
    if (String(s.sessionKey || '').trim() !== sk) return s
    if (!!s.isPinned === !!pinned) return s
    changed = true
    return { ...s, isPinned: !!pinned }
  })
  return changed ? sortSessionsForSidebar(next) : rows
}

/** API 刷新后与本地列表合并：保留置顶/新建草稿/当前会话标题 */
export function mergeSessionsFromApi(
  prev: ChatSessionRow[],
  apiRows: ChatSessionRow[],
  currentSessionKey: string,
  opts?: { liveEmployeeCodes?: ReadonlySet<string> | null },
): ChatSessionRow[] {
  const cur = String(currentSessionKey || '').trim()
  let next = dedupeSessionRows(
    stripDefaultMainSessionRows(apiRows).map((s) => ({
      ...s,
      context: mergePermissionFieldsIntoContext(s, s.context),
    })),
  ).filter((s) => !isDeletedChatSessionKey(String(s.sessionKey || '').trim()))

  const prevMap = new Map<string, ChatSessionRow>()
  for (const s of prev) {
    const k = String(s.sessionKey || '').trim()
    if (k && !isDeletedChatSessionKey(k)) prevMap.set(k, s)
  }

  const nextKeys = new Set(next.map((s) => String(s.sessionKey || '').trim()))
  let newSessions = prev.filter((s) => {
    const k = String(s.sessionKey || '').trim()
    return k && !nextKeys.has(k) && !isDeletedChatSessionKey(k)
  })

  // 员工孤儿会话剪枝：并集合并会把「本次接口没返回」的删员工残留行从 prev
  // 粘回侧栏（快照水合同理），这里按最新花名册对账剪掉。花名册未知（null，
  // 拉取失败）时跳过 —— 宁漏剪不误剪；当前会话豁免，避免正在看的对话被
  // ensureSessionRowPresent 换成「新对话」占位。
  const liveEmployeeCodes = opts?.liveEmployeeCodes
  if (liveEmployeeCodes) {
    const isPrunable = (s: ChatSessionRow) =>
      String(s.sessionKey || '').trim() !== cur && isOrphanEmployeeSessionRow(s, liveEmployeeCodes)
    next = next.filter((s) => !isPrunable(s))
    newSessions = newSessions.filter((s) => !isPrunable(s))
  }

  if (cur) {
    next = ensureSessionRowPresent(next, cur)
  }

  next = next.map((s) => {
    const sk = String(s.sessionKey || '').trim()
    const prevRow = sk ? prevMap.get(sk) : undefined
    if (!prevRow) return s
    const isCur = sk === cur
    const mergedIsPinned = resolveMergedSessionPin(sk, !!s.isPinned)
    const merged: ChatSessionRow = {
      ...s,
      isPinned: mergedIsPinned,
      pinOrder: mergedIsPinned
        ? Math.max(Number(s.pinOrder ?? 0), Number(prevRow.pinOrder ?? 0))
        : Number(s.pinOrder ?? 0),
      title: pickSessionRowTitle(sk, s.title, prevRow.title),
      ...(isCur
        ? {
            threadId: s.threadId ?? prevRow.threadId ?? null,
          }
        : {}),
    }
    if (isBackendRunActive(prevRow.runStatus) && !isBackendRunActive(s.runStatus)) {
      return {
        ...merged,
        runStatus: prevRow.runStatus,
        currentRunId: prevRow.currentRunId ?? s.currentRunId,
        currentTurnStartedAt: prevRow.currentTurnStartedAt ?? s.currentTurnStartedAt,
        currentTurnEndedAt: prevRow.currentTurnEndedAt ?? s.currentTurnEndedAt,
        updatedAt: Math.max(Number(prevRow.updatedAt) || 0, Number(s.updatedAt) || 0),
        lastActivity: Math.max(Number(prevRow.lastActivity) || 0, Number(s.lastActivity) || 0),
      }
    }
    // 用户停止后 refresh 竞态：本地已终态时，勿被后端尚未落库的 running 覆盖
    if (
      sk &&
      isSessionRecoveryCooldownActive(sk) &&
      isTerminalRunStatus(prevRow.runStatus) &&
      isBackendRunActive(s.runStatus)
    ) {
      return {
        ...merged,
        runStatus: prevRow.runStatus,
        currentRunId: prevRow.currentRunId ?? null,
        currentTurnStartedAt: prevRow.currentTurnStartedAt ?? s.currentTurnStartedAt,
        currentTurnEndedAt: prevRow.currentTurnEndedAt ?? s.currentTurnEndedAt,
      }
    }
    // 正常结束后的 refresh 竞态：本地已标终态且 turn 已 idle，勿被 DB 残留 running 刷回「运行中」
    if (
      sk &&
      isTerminalRunStatus(prevRow.runStatus) &&
      isBackendRunActive(s.runStatus) &&
      !isTurnBusy(getSessionRuntime(sk))
    ) {
      return {
        ...merged,
        runStatus: prevRow.runStatus,
        currentRunId: prevRow.currentRunId ?? null,
        currentTurnStartedAt: prevRow.currentTurnStartedAt ?? s.currentTurnStartedAt,
        currentTurnEndedAt: prevRow.currentTurnEndedAt ?? s.currentTurnEndedAt,
      }
    }
    // 计时器保护：同一回合内状态流转（如准备中→运行中）时，保留本地更早的起始时间
    // 防止 background_worker 启动时重置 current_turn_started_at 导致计时归零
    if (
      prevRow.runStatus &&
      isBackendRunActive(prevRow.runStatus) &&
      prevRow.currentTurnStartedAt &&
      (!s.currentTurnStartedAt || s.currentTurnStartedAt < prevRow.currentTurnStartedAt)
    ) {
      return {
        ...merged,
        currentTurnStartedAt: prevRow.currentTurnStartedAt,
      }
    }
    return merged
  })

  if (newSessions.length > 0) {
    next = [...newSessions, ...next]
  }

  if (cur) {
    next = ensureSessionRowPresent(next, cur)
  }

  return sortSessionsForSidebar(next)
}

/** 将 API 返回的 title 写入 localStorage 缓存 */
export function persistSessionTitlesFromRows(rows: ChatSessionRow[]): void {
  for (const s of rows) {
    const sk = String(s.sessionKey || '').trim()
    const t = String(s.title || '').trim()
    if (sk && t && !isPlaceholderSessionTitle(t)) {
      try {
        const names = getSessionNames()
        if (names[sk] !== t) {
          names[sk] = t
          localStorage.setItem(STORAGE_SESSION_NAMES_KEY, JSON.stringify(names))
        }
      } catch {
        /* ignore */
      }
    }
  }
}

export type SessionReselectAction =
  | { type: 'none'; reason: string }
  | { type: 'clear'; reason: string }
  | { type: 'select'; sessionKey: string; reason: string }

/** 刷新列表后决定是否自动重选会话 */
export function resolveSessionReselectAfterRefresh(opts: {
  mergedSessions: ChatSessionRow[]
  currentSessionKey: string
  selectedBeforeAwait: string
  selectedAfterAwait: string
  pendingNewAtStart: boolean
  /** Re-check at decision time — create may have started mid-refresh. */
  pendingNewNow?: boolean
  /** 工作台仪表盘空草稿（无 sessionKey）：禁止 first-selectable 抢走首页。 */
  preferHomeDraft?: boolean
  skipAutoReselect?: boolean
  refreshId: string
}): SessionReselectAction {
  const {
    mergedSessions,
    currentSessionKey,
    selectedBeforeAwait,
    selectedAfterAwait,
    pendingNewAtStart,
    pendingNewNow,
    preferHomeDraft,
    skipAutoReselect,
    refreshId,
  } = opts

  const pendingNew = !!(pendingNewAtStart || pendingNewNow)
  const sessionKeys = mergedSessions.map((s) => String(s.sessionKey || '')).filter(Boolean)
  const keys = new Set(sessionKeys)
  const curNow = currentSessionKey
  const curSelectable = curNow && !isDefaultMainSessionKey(curNow) ? curNow : ''
  const selectedAfter = String(selectedAfterAwait || '').trim()

  // 新建对话中：禁止回填「第一条历史会话」。
  // 不要 clear——create 可能已把 sessionRef 写成新 key，clear 会把新会话冲掉。
  if (pendingNew) {
    ssLog('refresh.skip', {
      refreshId,
      reason: 'pending-new-session',
      atStart: !!pendingNewAtStart,
      now: !!pendingNewNow,
      selected: skTail(selectedAfter),
      cur: skTail(curSelectable),
    })
    return { type: 'none', reason: 'pending-new-session' }
  }

  // 工作台首页：有意空选中，刷新时不要回填历史会话。
  if (preferHomeDraft && !selectedAfter && !curSelectable) {
    ssLog('refresh.skip', {
      refreshId,
      reason: 'home-draft',
    })
    return { type: 'none', reason: 'home-draft' }
  }

  // 部门群聊 key 虽会 ensure 进 sessions 表（时间线落库），侧栏「任务」已过滤；
  // 刷新仍不能清掉/改选当前选中的部门群表面。
  if (isDeptChatSessionKey(selectedAfter) || isDeptChatSessionKey(curSelectable)) {
    ssLog('refresh.skip', {
      refreshId,
      reason: 'dept-chat-surface',
      selected: skTail(selectedAfter || curSelectable),
    })
    return { type: 'none', reason: 'dept-chat-surface' }
  }

  if (selectedAfter && keys.has(selectedAfter)) {
    ssLog('refresh.skip', {
      refreshId,
      reason: 'selected-state-in-list',
      selected: skTail(selectedAfter),
    })
    return { type: 'none', reason: 'selected-state-in-list' }
  }

  if (curSelectable && keys.has(curSelectable)) {
    ssLog('refresh.skip', { refreshId, reason: 'current-in-list', cur: skTail(curSelectable) })
    return { type: 'none', reason: 'current-in-list' }
  }
  if (curSelectable && skipAutoReselect) {
    ssLog('refresh.skip', {
      refreshId,
      reason: 'skip-auto-reselect-with-cur',
      cur: skTail(curSelectable),
    })
    return { type: 'none', reason: 'skip-auto-reselect-with-cur' }
  }
  const curAfterAwait = String(currentSessionKey || '').trim()
  if (curAfterAwait && curAfterAwait !== selectedBeforeAwait) {
    ssLog('refresh.skip', {
      refreshId,
      reason: 'session-changed-during-await',
      before: skTail(selectedBeforeAwait),
      after: skTail(curAfterAwait),
    })
    return { type: 'none', reason: 'session-changed-during-await' }
  }
  if (selectedAfterAwait && !keys.has(selectedAfterAwait) && !skipAutoReselect) {
    ssLog('refresh.skip', {
      refreshId,
      reason: 'selected-not-in-list-yet',
      selected: skTail(selectedAfterAwait),
    })
    return { type: 'none', reason: 'selected-not-in-list-yet' }
  }
  if (curNow && isDefaultMainSessionKey(curNow)) {
    ssLog('refresh.reselect', { refreshId, reason: 'clear-default-main', to: '(empty)' })
    return { type: 'clear', reason: 'clear-default-main' }
  }
  if (skipAutoReselect) {
    ssLog('refresh.skip', { refreshId, reason: 'skip-auto-reselect-flag' })
    return { type: 'none', reason: 'skip-auto-reselect-flag' }
  }

  const pendingSession = sessionStorage.getItem('evopanel_pending_shell_session')
  if (pendingSession && keys.has(pendingSession)) {
    ssLog('refresh.reselect', {
      refreshId,
      reason: 'pending-shell-session',
      to: skTail(pendingSession),
    })
    return { type: 'select', sessionKey: pendingSession, reason: 'pending-shell-session' }
  }

  // 空选中时优先恢复 localStorage；员工面钉 last_employee / focused 岗位，
  // 禁止 first-selectable 落到同部门花名册第一个。
  const prefer = resolvePreferredSessionKeyFromStorage(mergedSessions)
  if (prefer) {
    ssLog('refresh.reselect', {
      refreshId,
      reason: 'last-selected-storage',
      to: skTail(prefer),
    })
    try {
      void import('../../chat-app/utils/storage.js').then((m) =>
        m.logSessionRestore?.('refresh_reselect', {
          reason: 'last-selected-storage',
          sessionKey: prefer.slice(0, 160),
          refreshId,
        }),
      )
    } catch {
      /* ignore */
    }
    return { type: 'select', sessionKey: prefer, reason: 'last-selected-storage' }
  }

  const firstSelectable = mergedSessions.find((s) => {
    const sk = String(s.sessionKey || '').trim()
    if (!sk || isDefaultMainSessionKey(sk)) return false
    // 部门群聊只该由用户点「进群」进入，禁止 refresh 自动选中
    if (isDeptChatSessionKey(sk)) return false
    return true
  })
  if (firstSelectable) {
    const sk = String(firstSelectable.sessionKey || '').trim()
    ssLog('refresh.reselect', { refreshId, reason: 'first-selectable', to: skTail(sk) })
    try {
      void import('../../chat-app/utils/storage.js').then((m) =>
        m.logSessionRestore?.('refresh_reselect', {
          reason: 'first-selectable',
          sessionKey: sk.slice(0, 160),
          refreshId,
        }),
      )
    } catch {
      /* ignore */
    }
    return { type: 'select', sessionKey: sk, reason: 'first-selectable' }
  }

  ssLog('refresh.reselect', { refreshId, reason: 'no-selectable', to: '(empty)' })
  return { type: 'clear', reason: 'no-selectable' }
}
