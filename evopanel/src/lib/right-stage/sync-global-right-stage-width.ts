/**
 * 功能页 `#global-right-stage-host` 与主对话右栏共用同一套宽度意图。
 * ChatApp 把 `--chat-right-panel-width` 写在 `.react-chat-main-body` 上；
 * 功能页看不见那层，若不在此同步，会落到另一套 CSS fallback，小V 看起来像两套壳。
 */
import { loadChatLayoutPrefs, saveChatLayoutPrefs } from '../chat-layout-storage.js'
import {
  RIGHT_PANEL_NARROW_LEGACY_PX,
  clampRightPanelWidth,
  defaultNarrowRightPanelWidth,
} from './right-stage-layout.js'

const STYLE_PROP = '--chat-right-panel-width'

function measureMainColWidth(): number {
  try {
    const el =
      document.getElementById('main-col') ||
      document.getElementById('main-body-row') ||
      document.documentElement
    const w = el?.clientWidth || 0
    return w > 0 ? w : Math.max(320, window.innerWidth || 1280)
  } catch {
    return 1280
  }
}

/** 解析当前应采用的右栏宽度（px），与 useChatLayoutResize 窄栏种子对齐。 */
export function resolveSharedRightPanelWidthPx(mainColWidth?: number): number {
  const bodyW = mainColWidth && mainColWidth > 0 ? mainColWidth : measureMainColWidth()
  const pref = loadChatLayoutPrefs().rightPanelWidthPx
  if (pref != null && Number.isFinite(pref) && pref > 0) {
    const seed =
      pref === RIGHT_PANEL_NARROW_LEGACY_PX ? defaultNarrowRightPanelWidth(bodyW) : pref
    return clampRightPanelWidth(seed, bodyW)
  }
  return defaultNarrowRightPanelWidth(bodyW)
}

/** 把右栏像素宽写到 `#main-col` / host / html（拖宽与 sync 共用）。 */
export function applyGlobalRightStageWidthPx(px: number): number {
  const bodyW = measureMainColWidth()
  const next = clampRightPanelWidth(px, bodyW)
  const value = `${next}px`
  try {
    const mainCol = document.getElementById('main-col')
    if (mainCol) mainCol.style.setProperty(STYLE_PROP, value)
    const host = document.getElementById('global-right-stage-host')
    if (host) host.style.setProperty(STYLE_PROP, value)
    document.documentElement.style.setProperty(STYLE_PROP, value)
  } catch {
    /* ignore */
  }
  return next
}

/**
 * 把共用宽度写到 `#main-col`（以及 host），供 `#global-right-stage-host` 的
 * `var(--chat-right-panel-width)` 命中与主对话相同的像素。
 */
export function syncGlobalRightStageWidth(opts?: { persistSeed?: boolean }): number {
  const bodyW = measureMainColWidth()
  const px = resolveSharedRightPanelWidthPx(bodyW)
  applyGlobalRightStageWidthPx(px)
  if (opts?.persistSeed) {
    const prefs = loadChatLayoutPrefs()
    if (prefs.rightPanelWidthPx == null) {
      saveChatLayoutPrefs({ ...prefs, rightPanelWidthPx: px })
    } else if (prefs.rightPanelWidthPx === RIGHT_PANEL_NARROW_LEGACY_PX) {
      saveChatLayoutPrefs({ ...prefs, rightPanelWidthPx: px })
    }
  }
  return px
}

export function clearGlobalRightStageWidthInline(): void {
  try {
    document.getElementById('main-col')?.style.removeProperty(STYLE_PROP)
    document.getElementById('global-right-stage-host')?.style.removeProperty(STYLE_PROP)
    // 不摘 html 上的变量：主对话仍可能依赖；仅在功能页关栏时清 host/main-col。
  } catch {
    /* ignore */
  }
}
