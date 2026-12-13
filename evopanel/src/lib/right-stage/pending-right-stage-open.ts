/**
 * 功能页「+」里点到会话级入口时：先跳主对话，再由 ChatApp 兑现开签。
 * 与主对话 launcher 同一套能力，避免功能页空回调「点了没反应」。
 */
export type PendingRightStageOpenKind =
  | 'xiaomi'
  | 'browser'
  | 'workspace'
  | 'workflow'
  | 'terminal'
  | 'employee-chat'
  | 'agent-app'
  | 'summary'
  | 'mind-map'

const KEY = 'evoflow:pending-right-stage-open'

export function stashPendingRightStageOpen(kind: PendingRightStageOpenKind): void {
  try {
    sessionStorage.setItem(KEY, JSON.stringify({ kind, at: Date.now() }))
  } catch {
    /* ignore */
  }
}

export function takePendingRightStageOpen(): PendingRightStageOpenKind | null {
  try {
    const raw = sessionStorage.getItem(KEY)
    if (!raw) return null
    sessionStorage.removeItem(KEY)
    const parsed = JSON.parse(raw) as { kind?: string; at?: number }
    const kind = String(parsed?.kind || '').trim() as PendingRightStageOpenKind
    const at = Number(parsed?.at || 0)
    // 超过 30s 的意图丢弃，避免脏状态误开
    if (!kind || (at > 0 && Date.now() - at > 30_000)) return null
    return kind
  } catch {
    try {
      sessionStorage.removeItem(KEY)
    } catch {
      /* ignore */
    }
    return null
  }
}

/** 不在主对话时：钉意图并跳 /chat。已在主对话则返回 false。 */
export async function navigateChatForRightStage(
  kind: PendingRightStageOpenKind,
): Promise<boolean> {
  try {
    const { getCurrentRoute, navigate } = await import('../../router.js')
    const route = String(getCurrentRoute() || '')
      .split('?')[0]
      .replace(/\/$/, '')
    if (route === '/chat' || route === '/chat-react') return false
    stashPendingRightStageOpen(kind)
    navigate('/chat')
    return true
  } catch {
    stashPendingRightStageOpen(kind)
    try {
      window.location.hash = '#/chat'
    } catch {
      /* ignore */
    }
    return true
  }
}
