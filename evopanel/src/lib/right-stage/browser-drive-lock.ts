/**
 * While the agent is driving the built-in browser, keep `browser:*` as the
 * right-stage foreground. Otherwise employeeProcess / platform forceExpand
 * steals `activeKey` and the HWND is parked — page runs but the user sees
 * the employee pane (2026-12-14 补票 vs sales-bot).
 *
 * Important: clearing `forceExpand` alone is NOT enough. `show()` activates when
 * `forceExpand || !pinAlive`; after session import / no pin, employee tabs still
 * steal. Callers must hard-block activation via
 * {@link shouldBlockRightStageStealForBrowserDrive}.
 *
 * 排查：控制台滤 `EvoFlow:right-stage` / `browser drive lock`；
 * 落盘开 `localStorage.setItem('ef.debug.rightStage.file','1')` 后搜 right-stage 日志。
 */

import { logRightStage } from './panel-set-debug-log.js'

let lockUntilMs = 0
let lockReason = ''
let lockMarkCount = 0

const DEFAULT_TTL_MS = 120_000

export function markBrowserDriveActive(
  reason = 'browser-drive',
  ttlMs: number = DEFAULT_TTL_MS,
): void {
  const prevUntil = lockUntilMs
  const prevReason = lockReason
  const ttl = Math.max(5_000, Math.min(Number(ttlMs) || DEFAULT_TTL_MS, 600_000))
  lockUntilMs = Date.now() + ttl
  lockReason = String(reason || 'browser-drive').trim() || 'browser-drive'
  lockMarkCount += 1
  const wasLocked = prevUntil > Date.now()
  logRightStage(
    wasLocked ? 'browser drive lock renew' : 'browser drive lock mark',
    {
      reason: lockReason,
      ttlMs: ttl,
      untilMs: lockUntilMs,
      remainingMs: ttl,
      markCount: lockMarkCount,
      prevReason: prevReason || '(none)',
      prevRemainingMs: Math.max(0, prevUntil - Date.now()),
    },
    { cat: 'panel' },
  )
}

export function clearBrowserDriveLock(reason = 'clear'): void {
  const prev = {
    reason: lockReason,
    remainingMs: Math.max(0, lockUntilMs - Date.now()),
    markCount: lockMarkCount,
  }
  lockUntilMs = 0
  lockReason = String(reason || 'clear')
  logRightStage(
    'browser drive lock clear',
    {
      clearReason: lockReason,
      prevReason: prev.reason || '(none)',
      prevRemainingMs: prev.remainingMs,
      markCount: prev.markCount,
    },
    { cat: 'panel' },
  )
}

export function isBrowserDriveLocked(nowMs: number = Date.now()): boolean {
  return lockUntilMs > nowMs
}

export function getBrowserDriveLockInfo(): {
  locked: boolean
  untilMs: number
  reason: string
  remainingMs: number
} {
  const now = Date.now()
  const remaining = Math.max(0, lockUntilMs - now)
  return {
    locked: remaining > 0,
    untilMs: lockUntilMs,
    reason: lockReason,
    remainingMs: remaining,
  }
}

/** Kinds that must not steal focus from an active browser drive. */
const DEFER_KINDS = new Set([
  'employeeprocess',
  'employee-process',
  'workflow',
  'collab',
  'shell-page',
  'shellpage',
  'file',
  'screenshot',
  'web-embed',
  'webembed',
])

function normalizeDeferKind(kind: string): string {
  return String(kind || '')
    .trim()
    .toLowerCase()
    .replace(/_/g, '-')
}

/**
 * True when this kind must not take `activeKey` / pin while the browser drive
 * lock is live. Does not require `activeKey` to already be `browser:*` — that
 * gate failed after a prior steal or when pinAlive was false.
 */
export function shouldBlockRightStageStealForBrowserDrive(kind: string): boolean {
  if (!isBrowserDriveLocked()) return false
  const k = normalizeDeferKind(kind)
  if (!k || k === 'browser' || k.startsWith('browser')) return false
  return DEFER_KINDS.has(k) || k.includes('employee')
}

/** @deprecated Prefer {@link shouldBlockRightStageStealForBrowserDrive}. */
export function shouldDeferForceExpandForBrowserDrive(kind: string): boolean {
  return shouldBlockRightStageStealForBrowserDrive(kind)
}
