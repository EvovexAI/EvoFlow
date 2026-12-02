/**
 * 部门群叫醒偏好。
 *
 * - autoHeadCatch：员工发言未 @ 任何人时，负责人是否兜底接住（UI：员工说话也接）。
 *   与用户发消息无关——用户未 @ 始终叫醒负责人。
 *
 * 持久化：以 panel.ui（SQLite）为准；localStorage 只作冷启动/离线缓存。
 * 只写 LS 时，切面板 / 重挂 webview 会丢，看起来像「关掉又自己开了」。
 */

import {
  getPanelSetting,
  patchPanelSettings,
} from '../../lib/panel-settings.js'

const LS_KEY = 'evoflow.deptGroup.wakePrefs.v1'
/** panel.ui 字段名 */
export const PANEL_KEY_AUTO_HEAD_CATCH = 'deptGroupAutoHeadCatch'

export type DeptGroupWakePrefs = {
  autoHeadCatch: boolean
}

export const DEFAULT_DEPT_GROUP_WAKE_PREFS: DeptGroupWakePrefs = {
  autoHeadCatch: true,
}

type PrefsListener = (prefs: DeptGroupWakePrefs) => void

const listeners = new Set<PrefsListener>()
let panelBridgeInstalled = false

function normalize(raw: unknown): DeptGroupWakePrefs {
  const o = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  return {
    autoHeadCatch: o.autoHeadCatch !== false,
  }
}

function readLocalCache(): DeptGroupWakePrefs | null {
  try {
    const raw = localStorage.getItem(LS_KEY)
    if (!raw) return null
    return normalize(JSON.parse(raw))
  } catch {
    return null
  }
}

function writeLocalCache(prefs: DeptGroupWakePrefs): void {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(prefs))
  } catch {
    /* ignore quota */
  }
}

function notify(prefs: DeptGroupWakePrefs): void {
  for (const cb of listeners) {
    try {
      cb(prefs)
    } catch {
      /* ignore */
    }
  }
}

function installPanelBridge(): void {
  if (panelBridgeInstalled || typeof window === 'undefined') return
  panelBridgeInstalled = true
  const syncFromPanel = () => {
    const v = getPanelSetting(PANEL_KEY_AUTO_HEAD_CATCH, undefined)
    if (v !== true && v !== false) return
    const next = { autoHeadCatch: v }
    writeLocalCache(next)
    notify(next)
  }
  window.addEventListener('evopanel:panel-settings-loaded', syncFromPanel)
  window.addEventListener('evopanel:panel-settings-changed', syncFromPanel)
}

export function loadDeptGroupWakePrefs(): DeptGroupWakePrefs {
  installPanelBridge()
  const fromPanel = getPanelSetting(PANEL_KEY_AUTO_HEAD_CATCH, undefined)
  if (fromPanel === true || fromPanel === false) {
    const prefs = { autoHeadCatch: fromPanel }
    writeLocalCache(prefs)
    return prefs
  }
  const fromLs = readLocalCache()
  if (fromLs) {
    // 一次性把 LS 迁到 panel.ui，避免下次冷启动又丢
    void patchPanelSettings(
      { [PANEL_KEY_AUTO_HEAD_CATCH]: fromLs.autoHeadCatch },
      { silent: true },
    )
    return fromLs
  }
  return { ...DEFAULT_DEPT_GROUP_WAKE_PREFS }
}

export function saveDeptGroupWakePrefs(
  patch: Partial<DeptGroupWakePrefs>,
): DeptGroupWakePrefs {
  installPanelBridge()
  const next = normalize({ ...loadDeptGroupWakePrefs(), ...patch })
  writeLocalCache(next)
  void patchPanelSettings(
    { [PANEL_KEY_AUTO_HEAD_CATCH]: next.autoHeadCatch },
    { silent: false },
  )
  notify(next)
  return next
}

export function subscribeDeptGroupWakePrefs(cb: PrefsListener): () => void {
  installPanelBridge()
  listeners.add(cb)
  return () => {
    listeners.delete(cb)
  }
}
