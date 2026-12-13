/**
 * 功能页（知识库 / 工作流 / 自动化…）全局右栏可见性。
 *
 * 会话级签（员工过程 / 文件树 / collab…）仍不得串到功能页；
 * 小V + 浏览器与主对话同壳，可在功能页直接开。
 */
import { normalizeRightStageKind, type RightStageSurface } from './right-stage-types.js'

/** 允许出现在功能页 GlobalRightStageHost 上的 kind。 */
export const FUNCTIONAL_PAGE_RIGHT_STAGE_KINDS = new Set<string>([
  'xiaomi',
  'browser',
  'employeeProcess',
])

export function isFunctionalPageRightStageKind(kind: string | null | undefined): boolean {
  const k = normalizeRightStageKind(String(kind || '').trim())
  return Boolean(k && FUNCTIONAL_PAGE_RIGHT_STAGE_KINDS.has(k))
}

export function filterTabsForFunctionalPage(
  tabs: readonly RightStageSurface[] | null | undefined,
): RightStageSurface[] {
  return (tabs || []).filter((t) => isFunctionalPageRightStageKind(t?.kind))
}

export function tabKeyOfSurface(tab: RightStageSurface): string {
  const kind = normalizeRightStageKind(tab.kind) || String(tab.kind || '').trim()
  const id = String(tab.id || 'primary').trim() || 'primary'
  return `${kind}:${id}`
}

/** 功能页用的 activeKey：仍可见则保留，否则落到最后一张可见签。 */
export function resolveFunctionalPageActiveKey(
  tabs: readonly RightStageSurface[],
  activeKey: string | null | undefined,
): string | null {
  const visible = filterTabsForFunctionalPage(tabs)
  if (visible.length === 0) return null
  const want = String(activeKey || '').trim()
  if (want && visible.some((t) => tabKeyOfSurface(t) === want)) return want
  return tabKeyOfSurface(visible[visible.length - 1]!)
}
