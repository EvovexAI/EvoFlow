/**
 * 非主对话页小V：已统一走 right-stage（#global-right-stage-host）。
 * 本文件仅保留 close / isOpen 兼容；open 一律转调 openXiaomiRightStage，
 * 不再挂独立 xm-v4-dock 外壳（与主对话两套 UI）。
 */
import { notifyLayoutChromeChanged } from '../../lib/layout-chrome.js'

let _open = false

function clearLegacyDockChrome() {
  try {
    const root = document.documentElement
    root.classList.remove('is-xm-docked')
    root.style.setProperty('--xm-dock-width', '0px')
    root.style.setProperty('--xm-v4-dock-width', '0px')
    delete root.dataset.xmV4Dock
  } catch {
    /* ignore */
  }
  try {
    document.getElementById('xiaomi-v4-dock-host')?.remove()
  } catch {
    /* ignore */
  }
  requestAnimationFrame(() => {
    notifyLayoutChromeChanged('dock-close')
  })
}

export function isXiaomiV4DockOpen() {
  // 独立 dock 已退役；若残留 DOM / dataset 仍视为开着，便于 toggle 收掉。
  try {
    if (_open) return true
    if (document.documentElement.dataset.xmV4Dock === '1') return true
    if (document.getElementById('xiaomi-v4-dock-host')) return true
  } catch {
    /* ignore */
  }
  return false
}

/**
 * @param {{ onClose?: () => void }} [opts]
 */
export function openXiaomiV4Dock(_opts = {}) {
  closeXiaomiV4Dock()
  // 旧独立 dock 外壳已弃用：与主对话共用 RightStagePanel。
  void import('../../lib/right-stage/open-right-stage-xiaomi.js')
    .then((m) => m.openXiaomiRightStage({ navigateToChat: false }))
    .catch((e) => console.warn('[xiaomi-v4-dock] redirect to right-stage failed', e))
}

export function closeXiaomiV4Dock() {
  _open = false
  clearLegacyDockChrome()
  try {
    window.dispatchEvent(new CustomEvent('evopanel:xiaomi-v4-dock', { detail: { open: false } }))
  } catch {
    /* ignore */
  }
}

export function toggleXiaomiV4Dock(opts = {}) {
  if (isXiaomiV4DockOpen()) closeXiaomiV4Dock()
  else openXiaomiV4Dock(opts)
}
