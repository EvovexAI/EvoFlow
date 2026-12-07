/**
 * Toast 通知组件
 */
import { isConnectivityToastNoise } from '../lib/user-facing-error.js'

/** @type {HTMLElement | null} */
let _container = null
/** @type {HTMLElement | null} */
let _containerTopRight = null
/** @type {Map<string, HTMLElement>} */
const _toastsByKey = new Map()

const SETTINGS_MODAL_ID = 'evopanel-settings-modal-overlay'
const SETTINGS_ERROR_ATTR = 'data-settings-modal-error'
/** Above `.react-chat-modal-overlay` (1000001) so toasts remain visible in Settings. */
const TOAST_ABOVE_MODAL_Z = '1000010'

function logConnectivityToastNoise(message, type) {
  const line = `[toast-suppressed:${type || 'info'}] ${message}`
  try {
    console.warn(line)
  } catch {
    /* ignore */
  }
  try {
    // 动态 import：避免 toast ↔ tauri-api 启动环；失败则只留 console
    void import('../lib/tauri-api.js')
      .then((m) => m.appendFrontendLog?.('warn', line))
      .catch(() => {})
  } catch {
    /* ignore */
  }
}

/** @param {'top-center' | 'top-right'} [position] */
function ensureContainer(position = 'top-center') {
  if (position === 'top-right') {
    if (!_containerTopRight) {
      _containerTopRight = document.createElement('div')
      _containerTopRight.className = 'toast-container toast-container--top-right'
      document.body.appendChild(_containerTopRight)
    }
    return _containerTopRight
  }
  if (!_container) {
    _container = document.createElement('div')
    _container.className = 'toast-container'
    document.body.appendChild(_container)
  }
  return _container
}

function isSettingsModalOpen() {
  return !!document.getElementById(SETTINGS_MODAL_ID)
}

function syncToastLayer() {
  const settingsOpen = isSettingsModalOpen()
  const modalOpen =
    !!document.querySelector('.modal-overlay') ||
    !!document.querySelector('.react-chat-modal-overlay')
  const elevate = modalOpen || settingsOpen
  for (const container of [_container, _containerTopRight]) {
    if (!container) continue
    container.classList.toggle('toast-container--modal-open', settingsOpen)
    container.classList.toggle('toast-container--elevated', modalOpen)
    container.style.zIndex = elevate ? TOAST_ABOVE_MODAL_Z : ''
  }
}

function ensureSettingsErrorBanner(overlay) {
  let banner = overlay.querySelector(`[${SETTINGS_ERROR_ATTR}]`)
  if (banner) return banner

  const card = overlay.querySelector('.react-chat-modal-card')
  if (!card) return null

  banner = document.createElement('div')
  banner.className = 'settings-modal-error-banner'
  banner.setAttribute(SETTINGS_ERROR_ATTR, '')
  banner.setAttribute('role', 'alert')
  banner.hidden = true

  const body = card.querySelector('.react-chat-modal-body')
  if (body) {
    card.insertBefore(banner, body)
  } else {
    card.appendChild(banner)
  }
  return banner
}

function showSettingsErrorBanner(message) {
  const overlay = document.getElementById(SETTINGS_MODAL_ID)
  if (!overlay) return

  const banner = ensureSettingsErrorBanner(overlay)
  if (!banner) return

  banner.textContent = message
  banner.hidden = false
  banner.classList.add('settings-modal-error-banner--visible')

  if (banner._hideTimer) clearTimeout(banner._hideTimer)
  banner._hideTimer = setTimeout(() => {
    banner.hidden = true
    banner.classList.remove('settings-modal-error-banner--visible')
  }, 6000)
}

function clearToastHideTimer(el) {
  if (el?._hideTimer) {
    clearTimeout(el._hideTimer)
    el._hideTimer = 0
  }
  if (el?._removeTimer) {
    clearTimeout(el._removeTimer)
    el._removeTimer = 0
  }
}

function scheduleToastRemove(el, duration, key) {
  clearToastHideTimer(el)
  el.style.opacity = ''
  el.style.transform = ''
  el.style.transition = ''
  el._hideTimer = setTimeout(() => {
    el.style.opacity = '0'
    el.style.transform = 'translateY(6px) scale(0.98)'
    el.style.transition = 'opacity 250ms var(--ease-out-soft, ease-out), transform 250ms var(--ease-out-soft, ease-out)'
    el._removeTimer = setTimeout(() => {
      if (key && _toastsByKey.get(key) === el) _toastsByKey.delete(key)
      el.remove()
    }, 250)
  }, duration)
}

/**
 * @param {string} message
 * @param {'info'|'success'|'warning'|'warn'|'error'} [type]
 *   `warn` 是 `warning` 的别名：全仓 pages/*.js 有十余处写 `'warn'`，而下面判样式
 *   只认 `warning`，传 warn 会落到默认样式（看着不黄）。入口归一化，一处修全部。
 * @param {{ duration?: number, action?: HTMLElement, key?: string, position?: 'top-center'|'top-right', force?: boolean, avatar?: { text: string, color?: string } }} [options]
 *   key: 相同 key 只保留一条（更新文案并重置计时），避免写入过程刷屏
 *   position: 默认 top-center；唤醒等旁路提示用 top-right，避免挡屏幕正中
 *   force: 强制弹出（默认会吞掉「服务连接异常」类连通性噪声，只写日志）
 *   avatar: 圆形字母头像（协作完成通知用，显示对方是谁）
 */
export function toast(message, type = 'info', options = {}) {
  const text = String(message ?? '').trim()
  if (!text) return
  // 【self-evolution-bot · 2026-12-06 · 第147轮 · 模型:deepseek-v4.1-flash】
  // `warn` → `warning` 归一化。此前判样式只认 'warning'，十余处 JS 调用点传 'warn'，
  // 结果警告提示显示成 info 灰样式（静默错型），且 TS 调用点被 tsc 判红。
  const t = type === 'warn' ? 'warning' : type

  // 服务连不上 / 启动中一类文案：用户看着难受，且 boot banner 已覆盖冷启动；
  // 默认只写 frontend 日志 + DevTools，不弹顶部通知。需要显示时传 force: true。
  if (!options.force && isConnectivityToastNoise(text)) {
    logConnectivityToastNoise(text, t)
    return
  }

  const duration = options.duration || 3000
  const action = options.action // 可选的操作按钮（DOM 元素）
  const key = typeof options.key === 'string' && options.key ? options.key : ''
  const position = options.position === 'top-right' ? 'top-right' : 'top-center'

  // 确保默认容器也存在，便于统一抬升层级
  ensureContainer('top-center')
  const container = ensureContainer(position)
  syncToastLayer()

  if ((t === 'error' || t === 'warning') && isSettingsModalOpen()) {
    showSettingsErrorBanner(text)
  }

  if (key) {
    const existing = _toastsByKey.get(key)
    if (existing && existing.isConnected) {
      existing.className = `toast ${t}`
      const textSpan = existing.querySelector('span')
      if (textSpan) textSpan.textContent = text
      else existing.textContent = text
      scheduleToastRemove(existing, duration, key)
      return
    }
  }

  const el = document.createElement('div')
  el.className = `toast ${t}`
  if (key) {
    el.dataset.toastKey = key
    _toastsByKey.set(key, el)
  }

  // 【self-evolution-bot · 2026-12-05 · 第145轮 · 模型:Xing4.1-Preview】
  // 协作完成通知加圆形字母头像，显示对方是谁。
  const avatar = options.avatar
  if (avatar && avatar.text) {
    const av = document.createElement('span')
    av.className = 'toast-avatar'
    av.textContent = String(avatar.text).slice(0, 2)
    av.style.background = avatar.color || 'var(--info)'
    el.appendChild(av)
  }

  const textSpan = document.createElement('span')
  textSpan.textContent = text
  el.appendChild(textSpan)

  // 如果有操作按钮，添加到 toast 中
  if (action instanceof HTMLElement) {
    el.appendChild(action)
  }

  container.appendChild(el)
  scheduleToastRemove(el, duration, key)
}

toast.success = (message, options = {}) => toast(message, 'success', options)
toast.error = (message, options = {}) => toast(message, 'error', options)
toast.warning = (message, options = {}) => toast(message, 'warning', options)
toast.info = (message, options = {}) => toast(message, 'info', options)
