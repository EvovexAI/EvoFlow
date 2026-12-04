/**
 * 左侧「部门」Tab 群聊：用合成 sessionKey，主区复用同一套壳，不另开路由。
 * key 形如 ``dept:{deptId}:chat``（会 ensure 进 sessions 表做时间线落库，
 * 但不在「任务」Tab 列表展示——入口只在「部门」Tab）。
 */

export const DEPT_CHAT_SESSION_PREFIX = 'dept:'
export const DEPT_CHAT_SESSION_SUFFIX = ':chat'
export const LS_FOCUSED_DEPT_ID = 'evopanel_shell_focused_dept_id'
/** 单部门 meta：跨冷启动保留，避免重启后干等 extended 路由十几秒才画群聊 */
const LS_DEPT_META_PREFIX = 'evo-dept-meta-v1:'
const SS_DEPT_META_PREFIX = 'evo-dept-meta:'

export type DeptChatMeta = {
  id: string
  name: string
  /** 部门头像预设 id（裸 id，如 ``studio``）；空则文字首字兜底 */
  avatar?: string
  /** 上传头像版本号，拼 URL 防缓存 */
  avatar_rev?: string
  head_agent_code?: string
  head_role_name?: string
  accent?: string
  members: Array<{
    agent_code: string
    role_name: string
    department?: string
    reports_to?: string
    status?: string
    busy?: boolean
  }>
}

const metaById = new Map<string, DeptChatMeta>()
const listeners = new Set<() => void>()

function notify() {
  listeners.forEach((fn) => {
    try {
      fn()
    } catch {
      /* ignore */
    }
  })
}

export function isDeptChatSessionKey(sessionKey: string | null | undefined): boolean {
  const sk = String(sessionKey || '').trim()
  return sk.startsWith(DEPT_CHAT_SESSION_PREFIX) && sk.endsWith(DEPT_CHAT_SESSION_SUFFIX)
}

export function deptIdFromSessionKey(sessionKey: string | null | undefined): string {
  const sk = String(sessionKey || '').trim()
  if (!isDeptChatSessionKey(sk)) return ''
  return sk.slice(DEPT_CHAT_SESSION_PREFIX.length, -DEPT_CHAT_SESSION_SUFFIX.length).trim()
}

export function deptChatSessionKey(deptId: string): string {
  const id = String(deptId || '').trim()
  if (!id) return ''
  return `${DEPT_CHAT_SESSION_PREFIX}${id}${DEPT_CHAT_SESSION_SUFFIX}`
}

/**
 * 缓存部门 meta。默认不写 LS_FOCUSED_DEPT_ID——批量拉目录时若逐个 remember，
 * 会把「当前聚焦部门」冲成列表最后一个，冷启动/侧栏表现像乱跳到某个群。
 * 用户真正进群时再传 ``{ focus: true }``。
 */
export function rememberDeptChatMeta(
  meta: DeptChatMeta,
  opts?: { focus?: boolean; touchTitle?: boolean },
) {
  const id = String(meta?.id || '').trim()
  if (!id) return
  metaById.set(id, { ...meta, id })
  try {
    if (opts?.focus) localStorage.setItem(LS_FOCUSED_DEPT_ID, id)
    const packed = JSON.stringify(metaById.get(id))
    sessionStorage.setItem(`${SS_DEPT_META_PREFIX}${id}`, packed)
    // 冷启动 sessionStorage 常空；localStorage 供「加载部门群聊…」秒开
    localStorage.setItem(`${LS_DEPT_META_PREFIX}${id}`, packed)
  } catch {
    /* ignore */
  }
  // 顶栏标题写成「部门名 N 人」，覆盖残留的 chat 主题（仅进群时）
  if (opts?.touchTitle !== false && opts?.focus) {
    try {
      const sk = deptChatSessionKey(id)
      const title = deptChatDisplayTitle(id)
      if (sk && title) {
        void import('./session-list/display.js').then((m) => {
          try {
            m.setSessionTitle(sk, title)
          } catch {
            /* ignore */
          }
        })
      }
    } catch {
      /* ignore */
    }
  }
  notify()
}

function parseDeptMetaRaw(raw: string | null): DeptChatMeta | null {
  if (!raw) return null
  try {
    const parsed = JSON.parse(raw) as DeptChatMeta
    if (!parsed?.id || !Array.isArray(parsed.members) || !parsed.members.length) return null
    return parsed
  } catch {
    return null
  }
}

export function getDeptChatMeta(deptId: string): DeptChatMeta | null {
  const id = String(deptId || '').trim()
  if (!id) return null
  const hit = metaById.get(id)
  if (hit?.members?.length) return hit
  try {
    const fromSs = parseDeptMetaRaw(sessionStorage.getItem(`${SS_DEPT_META_PREFIX}${id}`))
    if (fromSs) {
      metaById.set(id, fromSs)
      return fromSs
    }
  } catch {
    /* ignore */
  }
  try {
    const fromLs = parseDeptMetaRaw(localStorage.getItem(`${LS_DEPT_META_PREFIX}${id}`))
    if (fromLs) {
      metaById.set(id, fromLs)
      // 回填 session，本会话内后续读更快
      try {
        sessionStorage.setItem(`${SS_DEPT_META_PREFIX}${id}`, JSON.stringify(fromLs))
      } catch {
        /* ignore */
      }
      return fromLs
    }
  } catch {
    /* ignore */
  }
  return hit || null
}

/** 顶栏/侧栏展示：部门名 + 人数（常驻群，不要用 session 主题 chat） */
export function deptChatDisplayTitle(
  deptIdOrSessionKey: string | null | undefined,
): string {
  const raw = String(deptIdOrSessionKey || '').trim()
  if (!raw) return ''
  const id = isDeptChatSessionKey(raw) ? deptIdFromSessionKey(raw) : raw
  const meta = getDeptChatMeta(id)
  if (!meta?.name) return ''
  const n = Array.isArray(meta.members) ? meta.members.length : 0
  return n > 0 ? `${meta.name} ${n} 人` : meta.name
}

/** DB/解析残留的「chat」「uuid / chat」不当作用户标题 */
export function isWeakDeptChatTitle(title: string | null | undefined): boolean {
  const t = String(title || '').trim()
  if (!t) return true
  if (/^chat$/i.test(t)) return true
  if (/^[a-z0-9_-]{4,}\s*\/\s*chat$/i.test(t)) return true
  return false
}

export function loadFocusedDeptId(): string | null {
  try {
    const raw = String(localStorage.getItem(LS_FOCUSED_DEPT_ID) || '').trim()
    return raw || null
  } catch {
    return null
  }
}

export function subscribeDeptChatMeta(fn: () => void): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

const DEPT_ACCENTS = ['lead', 'commerce', 'content', 'opensource', 'knowledge', 'assistant'] as const

/** 模块级部门列表缓存：悬停预热 / 切 Tab 秒开，避免每次都亮「加载中…」 */
let cachedDeptList: DeptChatMeta[] | null = null
let cachedDeptListAt = 0
let deptListInflight: Promise<DeptChatMeta[]> | null = null
const DEPT_LIST_TTL_MS = 60_000

/** 有缓存即返回（可过期）；调用方用它秒开列表，再后台 force 刷新。 */
export function getCachedDeptList(): DeptChatMeta[] | null {
  return cachedDeptList?.length ? cachedDeptList : null
}

const LS_DEPT_LIST_KEY = 'evo-dept-list-v1'

export function setCachedDeptList(rows: DeptChatMeta[]) {
  cachedDeptList = rows
  cachedDeptListAt = Date.now()
  for (const row of rows) {
    try {
      // 只暖 meta，不改 focused dept / 不刷 session 标题
      rememberDeptChatMeta(row, { focus: false, touchTitle: false })
    } catch {
      /* ignore */
    }
  }
  try {
    localStorage.setItem(
      LS_DEPT_LIST_KEY,
      JSON.stringify({ at: cachedDeptListAt, rows }),
    )
  } catch {
    /* ignore */
  }
}

/** 冷启动：从 localStorage 回填模块缓存，侧栏/群聊可先画再等 Gateway。 */
export function hydrateDeptListFromDisk(): DeptChatMeta[] | null {
  if (cachedDeptList?.length) return cachedDeptList
  try {
    const raw = localStorage.getItem(LS_DEPT_LIST_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as { rows?: DeptChatMeta[]; at?: number }
    const rows = Array.isArray(parsed?.rows) ? parsed.rows : []
    if (!rows.length) return null
    cachedDeptList = rows
    cachedDeptListAt = Number(parsed.at) || 0
    for (const row of rows) {
      try {
        rememberDeptChatMeta(row, { focus: false, touchTitle: false })
      } catch {
        /* ignore */
      }
    }
    return rows
  } catch {
    return null
  }
}

/**
 * 把 `/proactive/departments`（已含 members）收成侧栏行。
 * 不再依赖二次 `/proactive/roles`——roles 在 Best-effort 车道，忙时 503 重试会把「加载中」拖很长。
 */
export function deptRowsFromDepartmentsApi(raw: unknown): DeptChatMeta[] {
  const departments = Array.isArray((raw as { departments?: unknown[] })?.departments)
    ? (raw as { departments: unknown[] }).departments
    : Array.isArray(raw)
      ? raw
      : []
  const rows: DeptChatMeta[] = []
  let ai = 0
  for (const d of departments) {
    const row = d as Record<string, unknown>
    const id = String(row?.id || '').trim()
    const name = String(row?.name || '').trim()
    if (!id || !name) continue
    const rawMembers = Array.isArray(row?.members) ? row.members : []
    const members: DeptChatMeta['members'] = []
    for (const m of rawMembers) {
      const mem = m as Record<string, unknown>
      const code = String(mem?.agent_code || mem?.code || '').trim()
      if (!code || code === 'main') continue
      members.push({
        agent_code: code,
        role_name: String(mem?.role_name || mem?.display_name || code).trim() || code,
        department: name,
        reports_to: String(mem?.reports_to || '').trim(),
        status: String(mem?.status || 'active').trim() || 'active',
        busy: false,
      })
    }
    if (!members.length) continue
    const avatar = String(row?.avatar || '').trim()
    const avatarRev = String(row?.avatar_rev || '').trim()
    const headCode = String(row?.head_agent_code || '').trim()
    const headLc = headCode.toLowerCase()
    // 负责人置顶，其余保持接口顺序
    if (headLc) {
      members.sort((a, b) => {
        const aH = a.agent_code.toLowerCase() === headLc
        const bH = b.agent_code.toLowerCase() === headLc
        if (aH && !bH) return -1
        if (!aH && bH) return 1
        return 0
      })
    }
    rows.push({
      id,
      name,
      ...(avatar ? { avatar } : {}),
      ...(avatarRev ? { avatar_rev: avatarRev } : {}),
      head_agent_code: headCode,
      head_role_name: String(row?.head_role_name || '').trim(),
      accent: DEPT_ACCENTS[ai % DEPT_ACCENTS.length],
      members,
    })
    ai += 1
  }
  return rows
}

/** 预热 / 切 Tab 共用：单飞 + TTL，失败保留旧缓存 */
export async function loadDeptChatList(opts?: {
  force?: boolean
}): Promise<DeptChatMeta[]> {
  const force = opts?.force === true
  if (!cachedDeptList?.length) hydrateDeptListFromDisk()
  const fresh =
    cachedDeptList &&
    cachedDeptList.length > 0 &&
    Date.now() - cachedDeptListAt <= DEPT_LIST_TTL_MS
  if (!force && fresh) return cachedDeptList!
  if (deptListInflight) return deptListInflight

  deptListInflight = (async () => {
    const { api } = await import('../../lib/tauri-api.js')
    const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))
    let last: unknown
    for (let i = 0; i < 3; i++) {
      try {
        const deptRes = await api.proactiveListDepartments()
        const rows = deptRowsFromDepartmentsApi(deptRes)
        setCachedDeptList(rows)
        return rows
      } catch (e) {
        last = e
        if (i < 2) await sleep(280 * (i + 1))
      }
    }
    if (cachedDeptList?.length) return cachedDeptList
    throw last
  })()

  try {
    return await deptListInflight
  } finally {
    deptListInflight = null
  }
}

export function prefetchDeptChatList(): void {
  void loadDeptChatList().catch(() => {})
}
