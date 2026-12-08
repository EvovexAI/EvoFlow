import { isSpecialWorkspaceGroupKey } from './workspace-groups.js'

export type WorkspaceSectionPreloadInput = {
  key: string
  rows: { length: number }
}

/**
 * 任务 Tab 分组树：展开态工作区需要按需拉目录会话。
 * 旧逻辑只 preload「已有行」的组 → 全局最近页没带上的目录会一直显示「暂无会话」，
 * 点工作空间 / 刷新才出现。空组也要进队列（ensureWorkspaceExpanded 已加载则 no-op）。
 */
export function collectWorkspaceKeysNeedingSessionPreload(
  sections: WorkspaceSectionPreloadInput[] | null | undefined,
  collapsedKeys: ReadonlySet<string>,
  cap = 6,
): string[] {
  if (!sections?.length || cap <= 0) return []
  const out: string[] = []
  const seen = new Set<string>()
  for (const section of sections) {
    if (out.length >= cap) break
    const key = String(section?.key || '').trim()
    if (!key || seen.has(key) || collapsedKeys.has(key)) continue
    if (isSpecialWorkspaceGroupKey(key)) continue
    seen.add(key)
    out.push(key)
  }
  return out
}

/** 组内空态文案：有会话计数 / 正在拉目录时不要谎称「暂无会话」。 */
export function emptyWorkspaceSectionLabel(opts: {
  loadingSessions?: boolean
  sessionCount?: number
}): string {
  if (opts.loadingSessions) return '加载中…'
  if ((Number(opts.sessionCount) || 0) > 0) return '加载中…'
  return '暂无会话'
}
