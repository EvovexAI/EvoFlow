/**
 * 整体界面缩放（Ctrl+= 放大 / Ctrl+- 缩小 / Ctrl+0 复位）
 * 独立于「字体大小」偏好：本模块用 CSS zoom 等比缩放整个界面（含布局），
 * 两者可叠加。宽度持久化在 localStorage（xm-ui-zoom）。
 */
const KEY = 'xm-ui-zoom'
const MIN = 0.8
const MAX = 2.0
const STEP = 0.1

let _scale = (() => {
  const n = Number(localStorage.getItem(KEY) || 1)
  return Number.isFinite(n) && n >= MIN && n <= MAX ? n : 1
})()

let _toastTimer = null

export function getUiZoom() {
  return _scale
}

export function setUiZoom(next) {
  setScale(next)
}

let _tauriApiPromise = null

async function apply() {
  // Tauri 桌面端：用原生页面缩放（CSS zoom 在 WebKit 里对固定定位侧栏缩放不均）
  if (window.__TAURI_INTERNALS__) {
    try {
      if (!_tauriApiPromise) {
        _tauriApiPromise = import('@tauri-apps/api/core').then((m) => m.invoke)
      }
      const invoke = await _tauriApiPromise
      await invoke('set_webview_zoom', { scale: _scale })
      return
    } catch (err) {
      // 【self-evolution-bot · 2026-12-06 · 第147轮 · 模型:deepseek-v4.1-flash】
      // 这条 catch 此前是静默的：回退到 CSS zoom 后 getBoundingClientRect 会真的
      // 变成「已缩放」的尺寸，而 readEmbedBounds 又乘了 uiZoom → 重复计数。
      // 也就是说「HWND 尺寸不对」的两种成因（ZoomFactor 路径 / CSS zoom 回退）
      // 在现场根本分不开。必须留一条带原因的落盘日志。
      logZoomProbe(`apply-fallback-css-zoom(${String(err).slice(0, 120)})`)
    }
  }
  document.documentElement.style.zoom = _scale === 1 ? '' : String(_scale)
}

function toast(text) {
  let el = document.getElementById('ui-zoom-toast')
  if (!el) {
    el = document.createElement('div')
    el.id = 'ui-zoom-toast'
    el.style.cssText =
      'position:fixed;left:50%;bottom:56px;transform:translateX(-50%);z-index:99999;' +
      'background:rgba(24,24,28,.88);color:#e4e4e7;font-size:13px;padding:8px 16px;' +
      'border-radius:999px;border:1px solid rgba(128,128,128,.4);backdrop-filter:blur(6px);' +
      'pointer-events:none;transition:opacity .25s;opacity:0'
    document.body.appendChild(el)
  }
  el.textContent = text
  el.style.opacity = '1'
  clearTimeout(_toastTimer)
  _toastTimer = setTimeout(() => { el.style.opacity = '0' }, 1200)
}

/**
 * 缩放口径探针：把「缩放前/后」的真实布局数字落进统一日志。
 *
 * 为什么必须打印：内嵌浏览器 HWND 是主窗 WebView2 之外的独立子窗口，不在
 * WebView2 ZoomFactor 的缩放树里。界面缩放后它该贴哪，完全取决于
 * `innerWidth/innerHeight` 与 `getBoundingClientRect()` 到底随缩放变化还是不变：
 * - 若随缩放变化（浏览器语义），`readEmbedBounds` 里的 `× uiZoom` 就是重复计数；
 * - 若不变（CSS zoom 语义），`× uiZoom` 才成立。
 * 这两件事此前只写在注释里当假设，现场没有一条成对样本，本轮起每次缩落两组数。
 */
function logZoomProbe(stage) {
  try {
    // 两套槽位一起采：原生内嵌浏览器 HWND 贴的是 `.browser-panel-embed-slot`，
    // Browser Use 自由尺寸面板贴的是 `browser-responsive-viewport`。两者口径不必然一致，
    // 缩放出问题时要能一眼看出是哪一个没跟上。
    const pick = (sel) => {
      const el = document.querySelector(sel)
      if (!el) return '(none)'
      const r = el.getBoundingClientRect()
      return `(${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)})`
    }
    const payload =
      `[ui-zoom] ${stage} scale=${_scale} ` +
      `inner=(${window.innerWidth}x${window.innerHeight}) ` +
      `dpr=${window.devicePixelRatio || 1} ` +
      `docClient=(w${document.documentElement.clientWidth},h${document.documentElement.clientHeight}) ` +
      `body=(w${document.body ? document.body.clientWidth : 0}) ` +
      `embedSlot=${pick('.browser-panel-embed-slot')} ` +
      `responsiveSlot=${pick('[data-testid="browser-responsive-viewport"]')}`
    console.info(payload)
    // 统一日志是排查主入口；失败不影响缩放本身。
    import('./browser-unified-log.js')
      .then(({ blog }) => blog('info', payload))
      .catch(() => {})
  } catch (err) {
    console.warn('[ui-zoom] probe failed', err)
  }
}

function setScale(next) {
  const v = Math.min(MAX, Math.max(MIN, Math.round(next * 10) / 10))
  if (v === _scale) return
  // 【self-evolution-bot · 2026-12-06 · 第147轮 · 模型:deepseek-v4.1-flash】
  // 界面缩放前后成对采数：缺这一对样本时，「HWND 不跟随缩放」只能靠猜是
  // DOM 矩形变了还是 DPR 变了。apply 后要等两帧再采（ZoomFactor 落地后
  // 布局/DPR 至少跨一帧才稳定）。
  logZoomProbe(`before ${Math.round(_scale * 100)}%→${Math.round(v * 100)}%`)
  _scale = v
  localStorage.setItem(KEY, String(_scale))
  // 等原生 ZoomFactor / CSS zoom 真正落地再通知：否则浏览器 HWND 会按旧布局贴位。
  void Promise.resolve(apply()).finally(() => {
    requestAnimationFrame(() => {
      requestAnimationFrame(() => logZoomProbe(`after ${Math.round(_scale * 100)}%`))
    })
    try {
      window.dispatchEvent(new CustomEvent('ui-zoom-change', { detail: { scale: _scale } }))
    } catch { /* ignore */ }
    try {
      // 动态 import 避免与 layout-chrome 循环依赖；失败则仅靠 ui-zoom-change。
      import('./layout-chrome.js')
        .then(({ notifyLayoutChromeChanged }) => {
          notifyLayoutChromeChanged(`ui-zoom:${Math.round(_scale * 100)}`)
        })
        .catch(() => {})
    } catch { /* ignore */ }
  })
  toast(`界面缩放 ${Math.round(_scale * 100)}%`)
}

export function initUiZoom() {
  apply()
  window.addEventListener(
    'keydown',
    (e) => {
      if (!e.ctrlKey || e.altKey || e.metaKey) return
      const k = e.key
      if (k === '=' || k === '+' || e.code === 'NumpadAdd') {
        e.preventDefault()
        setScale(_scale + STEP)
      } else if (k === '-' || e.code === 'NumpadSubtract') {
        e.preventDefault()
        setScale(_scale - STEP)
      } else if (k === '0' || e.code === 'Numpad0') {
        e.preventDefault()
        setScale(1)
      }
    },
    { passive: false },
  )
  // Ctrl + 滚轮：只拦截不缩放（桌面客户端不需要滚轮缩放；
  // 若不 preventDefault，WebView2 会走原生浏览器缩放，整个界面照样变大变小）
  window.addEventListener(
    'wheel',
    (e) => {
      if (!e.ctrlKey || e.altKey || e.metaKey) return
      e.preventDefault()
    },
    { passive: false },
  )
}
