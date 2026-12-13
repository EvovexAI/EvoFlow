/**
 * Agent 应用 iframe sandbox / 就地导航。
 *
 * 网页版：扩展页在 iframe 里。默认若带 allow-popups，站点里的
 * target=_blank / window.open 会新开浏览器标签，把人带出 EvoFlow。
 * 默认去掉 allow-popups；同域时可注入脚本把弹窗改成 iframe 内跳转。
 *
 * 若业务确实要外开，manifest 写 ui.allow_popups=true，或 sandbox 里显式带 allow-popups。
 */

/** @type {readonly string[]} */
export const DEFAULT_UI_EXTENSION_SANDBOX = Object.freeze([
  'allow-scripts',
  'allow-same-origin',
  'allow-forms',
  'allow-downloads',
  'allow-modals',
])

/**
 * @param {object | null | undefined} manifest
 * @returns {string[]}
 */
export function resolveUiExtensionSandbox(manifest) {
  const ui = manifest?.ui && typeof manifest.ui === 'object' ? manifest.ui : {}
  const raw = Array.isArray(ui.sandbox)
    ? ui.sandbox.map((s) => String(s || '').trim()).filter(Boolean)
    : []
  const tokens = raw.length ? [...raw] : [...DEFAULT_UI_EXTENSION_SANDBOX]

  const allowPopups =
    ui.allow_popups === true ||
    ui.allowPopups === true ||
    String(ui.popup_behavior || ui.popupBehavior || '').toLowerCase() === 'external'

  const withoutPopup = tokens.filter(
    (t) => t !== 'allow-popups' && t !== 'allow-popups-to-escape-sandbox',
  )
  if (allowPopups) {
    if (!withoutPopup.includes('allow-popups')) withoutPopup.push('allow-popups')
    return withoutPopup
  }
  return withoutPopup
}

/**
 * @param {string[] | string | null | undefined} sandbox
 * @returns {string}
 */
export function sandboxTokensToAttr(sandbox) {
  if (Array.isArray(sandbox)) {
    return sandbox.map((s) => String(s || '').trim()).filter(Boolean).join(' ')
  }
  const raw = String(sandbox || '').trim()
  return raw || DEFAULT_UI_EXTENSION_SANDBOX.join(' ')
}

/**
 * 同域 iframe：把 window.open / target=_blank 改成壳内跳转。
 * 跨域会 SecurityError，静默跳过（此时靠去掉 allow-popups 拦新标签）。
 *
 * @param {HTMLIFrameElement | null | undefined} iframe
 * @returns {boolean} 是否注入成功
 */
export function installUiExtensionInPlaceNavigation(iframe) {
  if (!iframe || !(iframe instanceof HTMLIFrameElement)) return false
  try {
    const win = iframe.contentWindow
    const doc = iframe.contentDocument
    if (!win || !doc) return false

    const mark = '__evoflowUiextInPlaceNav'
    if (win[mark]) return true
    win[mark] = true

    const go = (url) => {
      const next = String(url || '').trim()
      if (!next || /^(javascript:|data:|blob:)/i.test(next)) return null
      try {
        // 相对路径按 iframe 文档解析
        return new URL(next, doc.baseURI || win.location.href).href
      } catch {
        return null
      }
    }

    const originalOpen = win.open.bind(win)
    win.open = function evoflowInPlaceOpen(url, target, features) {
      const href = go(url)
      if (href) {
        try {
          win.location.assign(href)
          return win
        } catch {
          /* fall through */
        }
      }
      // 无 URL 的 window.open()（测弹窗能力等）仍走原生
      if (!String(url || '').trim()) return originalOpen(url, target, features)
      return null
    }

    doc.addEventListener(
      'click',
      (event) => {
        const a = event.target?.closest?.('a[href]')
        if (!a) return
        const target = String(a.getAttribute('target') || '').toLowerCase()
        if (target !== '_blank' && target !== '_new') return
        const href = go(a.href || a.getAttribute('href'))
        if (!href) return
        event.preventDefault()
        event.stopPropagation()
        try {
          win.location.assign(href)
        } catch {
          /* ignore */
        }
      },
      true,
    )
    return true
  } catch {
    return false
  }
}
