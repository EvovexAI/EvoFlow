/**
 * 客户端全局插件目录：统一走 Gateway GET /api/plugins/overview，
 * 进程内缓存 + 并发去重。工作台「+」面板、主对话「+」面板共用。
 */
import { gatewayProxy } from './tauri-api.js'
import { isZhLocale, resolveOfficialPluginZh } from './official-plugin-zh.js'

/**
 * @typedef {{
 *   id: string,
 *   name: string,
 *   label: string,
 *   description: string,
 *   version?: string,
 *   marketplace: string,
 *   componentTypes?: string[],
 *   iconUrl?: string,
 *   enabled: boolean,
 * }} PluginCatalogEntry
 */

/** @type {PluginCatalogEntry[] | null} */
let _cached = null
/** @type {Promise<PluginCatalogEntry[]> | null} */
let _inflight = null
/** @type {Set<(rows: PluginCatalogEntry[]) => void>} */
const _listeners = new Set()

/**
 * @param {Record<string, unknown>} row
 * @returns {PluginCatalogEntry | null}
 */
function normalizePluginRow(row) {
  const id = String(row?.id || '').trim()
  const name = String(row?.name || '').trim()
  if (!id && !name) return null
  const listing = row?.listing && typeof row.listing === 'object' ? row.listing : null
  let label = String(listing?.displayName || name || id).trim() || id
  let description = String(row?.description || listing?.description || '').trim()
  // listing 已带 i18n 时优先；否则 zh 环境用官方中文兜底表。
  const i18nName =
    listing?.displayNameI18n && typeof listing.displayNameI18n === 'object'
      ? listing.displayNameI18n['zh-CN'] || listing.displayNameI18n.zh || listing.displayNameI18n['zh-Hans']
      : ''
  const i18nDesc =
    listing?.descriptionI18n && typeof listing.descriptionI18n === 'object'
      ? listing.descriptionI18n['zh-CN'] || listing.descriptionI18n.zh || listing.descriptionI18n['zh-Hans']
      : ''
  if (i18nName) label = String(i18nName).trim() || label
  if (i18nDesc) description = String(i18nDesc).trim() || description
  if (isZhLocale() && (!i18nName || !i18nDesc)) {
    const zh = resolveOfficialPluginZh(name || id)
    if (zh) {
      if (!i18nName) label = zh.label
      if (!i18nDesc) description = zh.description
    }
  }
  return {
    id: id || name,
    name: name || id,
    label,
    description,
    version: row?.version != null ? String(row.version) : undefined,
    marketplace: String(row?.marketplace || '').trim(),
    componentTypes: Array.isArray(row?.componentTypes)
      ? row.componentTypes.map((t) => String(t))
      : undefined,
    iconUrl: listing?.icon
      ? String(listing.icon)
      : name
        ? `/api/plugins/icon/${name}`
        : undefined,
    enabled: row?.enabled !== false,
  }
}

/** @param {PluginCatalogEntry[]} rows */
function notifyListeners(rows) {
  for (const fn of _listeners) {
    try {
      fn(rows)
    } catch {
      /* ignore subscriber errors */
    }
  }
}

/** @param {PluginCatalogEntry[]} rows */
function commitCache(rows) {
  _cached = rows
  _inflight = null
  notifyListeners(rows)
  return rows
}

/** 安装/卸载/启停后调用，使下次 load 重新拉取。 */
export function invalidatePluginCatalog() {
  _cached = null
  _inflight = null
}

/** 订阅目录变更（缓存刷新后通知 React 等 UI）。 */
export function subscribePluginCatalog(listener) {
  _listeners.add(listener)
  if (_cached) listener(_cached)
  return () => _listeners.delete(listener)
}

/**
 * 用设置页 overview 结果直接灌入缓存（避免再打一轮 /overview）。
 * @param {Array<Record<string, unknown>> | null | undefined} installedPlugins
 */
export function seedPluginCatalogFromOverview(installedPlugins) {
  const rows = (Array.isArray(installedPlugins) ? installedPlugins : [])
    .map(normalizePluginRow)
    .filter(Boolean)
  commitCache(rows)
  return rows
}

/**
 * 加载已安装插件目录（全局缓存，并发去重）。
 * @param {{ force?: boolean, enabledOnly?: boolean }} [opts]
 * @returns {Promise<PluginCatalogEntry[]>}
 */
export async function loadPluginCatalog(opts = {}) {
  const { force = false, enabledOnly = false } = opts

  if (!force && _cached) {
    return enabledOnly ? _cached.filter((p) => p.enabled) : _cached.slice()
  }

  if (!force && _inflight) {
    const rows = await _inflight
    return enabledOnly ? rows.filter((p) => p.enabled) : rows.slice()
  }

  _inflight = (async () => {
    try {
      const body = await gatewayProxy('GET', '/api/plugins/overview')
      const raw = Array.isArray(body?.installedPlugins) ? body.installedPlugins : []
      const rows = raw.map(normalizePluginRow).filter(Boolean)
      return commitCache(rows)
    } catch (e) {
      // 瞬时失败（网关未就绪 / Best-effort 503）不得把空数组写进缓存：
      // `_cached = []` 仍是 truthy，后续 load 会一直命中空目录，表现成
      // 「新对话看不到插件、有时两边都空」。保留旧缓存；无缓存则返回 [] 且不 commit。
      _inflight = null
      console.warn('[plugin-catalog] overview failed:', e?.message || e)
      if (_cached) return _cached
      return []
    }
  })()

  const rows = await _inflight
  return enabledOnly ? rows.filter((p) => p.enabled) : rows.slice()
}

/** 应用启动或进入工作台时可预拉取，避免首次点「+」才请求。 */
export function prefetchPluginCatalog() {
  if (_cached || _inflight) return _inflight
  return loadPluginCatalog().catch(() => [])
}

/** 强制刷新并返回最新目录（变更后 UI 主动 reload 用）。 */
export async function reloadPluginCatalog(opts = {}) {
  invalidatePluginCatalog()
  return loadPluginCatalog({ ...opts, force: true })
}

/** @returns {PluginCatalogEntry[] | null} */
export function getCachedPluginCatalog() {
  return _cached ? _cached.slice() : null
}
