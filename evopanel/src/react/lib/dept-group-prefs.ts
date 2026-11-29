/**
 * 部门群叫醒偏好（本机 localStorage）。
 *
 * - autoHeadCatch：员工发言未 @ 任何人时，负责人是否兜底接住（UI：员工说话也接）。
 *   与用户发消息无关——用户未 @ 始终叫醒负责人。
 */

const LS_KEY = 'evoflow.deptGroup.wakePrefs.v1'

export type DeptGroupWakePrefs = {
  autoHeadCatch: boolean
}

export const DEFAULT_DEPT_GROUP_WAKE_PREFS: DeptGroupWakePrefs = {
  autoHeadCatch: true,
}

type PrefsListener = (prefs: DeptGroupWakePrefs) => void

const listeners = new Set<PrefsListener>()

function normalize(raw: unknown): DeptGroupWakePrefs {
  const o = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  return {
    autoHeadCatch: o.autoHeadCatch !== false,
  }
}

export function loadDeptGroupWakePrefs(): DeptGroupWakePrefs {
  try {
    const raw = localStorage.getItem(LS_KEY)
    if (!raw) return { ...DEFAULT_DEPT_GROUP_WAKE_PREFS }
    return normalize(JSON.parse(raw))
  } catch {
    return { ...DEFAULT_DEPT_GROUP_WAKE_PREFS }
  }
}

export function saveDeptGroupWakePrefs(
  patch: Partial<DeptGroupWakePrefs>,
): DeptGroupWakePrefs {
  const next = normalize({ ...loadDeptGroupWakePrefs(), ...patch })
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(next))
  } catch {
    /* ignore quota */
  }
  for (const cb of listeners) {
    try {
      cb(next)
    } catch {
      /* ignore */
    }
  }
  return next
}

export function subscribeDeptGroupWakePrefs(cb: PrefsListener): () => void {
  listeners.add(cb)
  return () => {
    listeners.delete(cb)
  }
}
