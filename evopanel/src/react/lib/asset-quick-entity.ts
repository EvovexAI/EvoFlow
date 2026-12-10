/**
 * 资产沉淀条：决定统计/深链落到哪个实体。
 *
 * 员工会话必须带 entityType=employee；码还没到时绝不能回落到「我」，
 * 否则会串台显示用户资产数字，点「查看资产中心」也跳到我的目录。
 */

export type AssetQuickEntity = {
  entityType: string
  entityId: string
}

/** 打开资产中心时落到指定实体（员工会话必须带 entity，否则会落到「我」）。 */
export function assetsCenterHref(opts?: {
  entityType?: string | null
  entityId?: string | null
}): string {
  const et = String(opts?.entityType || '').trim()
  const eid = String(opts?.entityId || '').trim()
  if (!et || !eid) return '#/assets'
  const params = new URLSearchParams()
  params.set('entityType', et)
  params.set('entityId', eid)
  return `#/assets?${params.toString()}`
}

/**
 * 从 props 解析目标实体。
 * - 完整 et+eid → 用它
 * - 已声明 employee/agent 但缺 id → pending（等码，禁止回落「我」）
 * - 都空 → null（调用方可再解析「我」）
 */
export function pickAssetQuickEntity(opts: {
  entityType?: string | null
  entityId?: string | null
}): AssetQuickEntity | 'pending' | null {
  const et = String(opts.entityType || '').trim()
  const eid = String(opts.entityId || '').trim()
  if (et && eid) return { entityType: et, entityId: eid }
  const etLower = et.toLowerCase()
  if (etLower === 'employee' || etLower === 'agent') return 'pending'
  return null
}

/** href / 标题用：props 优先于过期的 resolved（防竞态把 employee 盖成 user）。 */
export function effectiveAssetQuickEntity(opts: {
  entityType?: string | null
  entityId?: string | null
  resolved?: AssetQuickEntity | null
}): AssetQuickEntity | null {
  const picked = pickAssetQuickEntity(opts)
  if (picked && picked !== 'pending') return picked
  if (picked === 'pending') return null
  const r = opts.resolved
  if (r && String(r.entityType || '').trim() && String(r.entityId || '').trim()) {
    return { entityType: String(r.entityType).trim(), entityId: String(r.entityId).trim() }
  }
  return null
}
