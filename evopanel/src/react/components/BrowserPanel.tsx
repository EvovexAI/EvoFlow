import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode, type RefObject } from 'react'
import {
  browserEmbedClose,
  browserEmbedExists,
  browserEmbedProbeCoords,
  browserEmbedReload,
  browserEmbedSetZoom,
  browserEmbedSupported,
  browserEmbedSupportedSync,
  clearBrowserEmbedCdp,
  registerBrowserEmbedCdp,
} from '../../lib/browser-embed-client.js'
import {
  currentEmbedPlacement,
  ensureNativeEmbed,
  getEmbedGateEpoch,
  getGlobalOverlayDepth,
  NATIVE_EMBED_THREAD_ID,
  reportEmbedSlot,
} from '../../lib/browser-embed-surface.js'
import { blog, blogTimeline } from '../../lib/browser-unified-log.js'
import { getUiZoom } from '../../lib/ui-zoom.js'
import { useGlobalOverlayWhen } from '../hooks/useGlobalOverlayWhen.js'
import { DropdownSelect } from './DropdownSelect.js'
import {
  buildBrowserStreamPath,
  connectBrowserStream,
  restartBrowserStream,
} from '../../lib/browser-stream-client.js'
import {
  clickBrowserAt,
  scrollBrowserBy,
  sendBrowserCommand,
  listBrowserTabs,
  DEFAULT_BROWSER_VIEWPORT,
  setBrowserViewport,
  type BrowserViewportPresetId,
  type BrowserViewportSize,
} from '../../lib/browser-viewport-client.js'
import {
  getBrowserRuntimeSnapshot,
  applyBrowserCommandResponse,
  isUserNavigateIntent,
  markUserNavigateIntent,
  pushBrowserTabHistory,
  setBrowserTabs,
  stepBrowserTabHistory,
  subscribeBrowserRuntime,
} from '../../lib/browser-panel-store.js'
import {
  isBrowserInternalErrorUrl,
  isNavigableBrowserUrl,
  isSameBrowserLoad,
  sanitizeBrowserPageUrl,
} from '../../lib/browser-page-url.js'
import {
  clearBrowserDebug,
  dbgLog,
  dbgWarn,
  getBrowserDebugSnapshot,
  subscribeBrowserDebug,
  type BrowserDebugEntry,
} from '../../lib/browser-debug-log.js'

export type BrowserStreamStatus = 'connecting' | 'live' | 'reconnecting' | 'error' | 'closed' | 'idle'

/** Zoom presets ported from ZCode browser viewport zoom (fit + fixed percentages). */
const ZOOM_OPTIONS = ['fit', '50', '67', '75', '100', '125', '150', '200'] as const
type ZoomOption = (typeof ZOOM_OPTIONS)[number]
const EMBED_ZOOM_STORAGE_KEY = 'evoflow-browser-embed-zoom-v3'
/** 打开时固定 75%，不跟槽位宽窄自动变。 */
const DEFAULT_EMBED_ZOOM: ZoomOption = '75'

function readStoredEmbedZoom(): ZoomOption {
  try {
    const raw = String(localStorage.getItem(EMBED_ZOOM_STORAGE_KEY) || '').trim()
    if ((ZOOM_OPTIONS as readonly string[]).includes(raw)) return raw as ZoomOption
  } catch {
    /* ignore */
  }
  return DEFAULT_EMBED_ZOOM
}

/**
 * 按槽位 CSS 像素估 ZoomFactor。
 * 右栏很窄时压到 ~50%，方便一屏多看；窗口放大、槽位变宽后提到 ~100%。
 */
function fitZoomFromSlot(cssWidth: number, cssHeight: number): number {
  const w = Math.max(0, cssWidth)
  const h = Math.max(0, cssHeight)
  let factor: number
  if (w < 480) factor = 0.5
  else if (w < 620) factor = 0.55
  else if (w < 760) factor = 0.65
  else if (w < 920) factor = 0.8
  else if (w < 1100) factor = 0.9
  else factor = 1.0
  if (h > 0 && h < 400 && factor > 0.55) factor = Math.max(0.5, factor - 0.1)
  if (h >= 720 && w >= 920) factor = Math.min(1.1, factor + 0.05)
  return Math.min(1.25, Math.max(0.5, Math.round(factor * 100) / 100))
}

function embedZoomFactor(zoom: ZoomOption, slotCssWidth = 0, slotCssHeight = 0): number {
  if (zoom === 'fit') return fitZoomFromSlot(slotCssWidth, slotCssHeight)
  const n = Number(zoom)
  if (!Number.isFinite(n) || n <= 0) return fitZoomFromSlot(slotCssWidth, slotCssHeight)
  return Math.min(2.5, Math.max(0.5, n / 100))
}



function formatDisplayUrl(raw: string): string {
  const url = String(raw || '').trim()
  if (!url) return ''
  // about:blank（新标签/空白页）在地址栏里只显示成没头没尾的「blank」，
  // 留空让 placeholder 出来；其它 about: 页同样按无地址处理。
  if (url.startsWith('about:')) return ''
  try {
    const u = new URL(url)
    const path = u.pathname === '/' ? '' : u.pathname.replace(/\/$/, '')
    // 用 host（含非默认端口），不要只用 hostname——否则 127.0.0.1:8769 会显示成 127.0.0.1。
    return `${u.host}${path}${u.search || ''}`
  } catch {
    return url
  }
}

function GlobeNetworkIcon({ className }: { className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      aria-hidden
    >
      <circle cx="12" cy="12" r="9" />
      <path d="M3 12h18" />
      <path d="M12 3c2.8 3.2 4.2 7 4.2 9s-1.4 5.8-4.2 9" />
      <path d="M12 3c-2.8 3.2-4.2 7-4.2 9s1.4 5.8 4.2 9" />
    </svg>
  )
}

function BrowserPanelIcon({ className }: { className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      aria-hidden
    >
      <rect x="3" y="4" width="18" height="16" rx="2.5" />
      <path d="M3 8.5h18" />
      <circle cx="7" cy="6.25" r="0.9" fill="currentColor" stroke="none" />
      <circle cx="10" cy="6.25" r="0.9" fill="currentColor" stroke="none" />
      <path d="M8 13h8M8 16h5" strokeLinecap="round" />
    </svg>
  )
}

function ExternalLinkIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="14"
      height="14"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <path d="M14 5h5v5" />
      <path d="M10 14L19 5" />
      <path d="M19 14v5H5V5h5" />
    </svg>
  )
}

function RefreshIcon({ className }: { className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 24 24"
      width="15"
      height="15"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      aria-hidden
    >
      <path d="M21 12a9 9 0 1 1-2.64-6.36" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M21 3v6h-6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function LiveSpinner() {
  return <span className="browser-panel-spinner" aria-hidden />
}

/** ZCode BrowserEmptyState：未导航时只显示地球和文字，不转圈。 */
function BrowserEmptyState({
  onOpenLocalFile,
  onOpenLocalFolder,
}: {
  onOpenLocalFile?: () => void
  onOpenLocalFolder?: () => void
} = {}) {
  return (
    <div className="browser-panel-empty" role="status">
      <div className="browser-panel-empty-inner">
        <GlobeNetworkIcon className="browser-panel-empty-icon" />
        <h3 className="browser-panel-empty-title">浏览器</h3>
        <p className="browser-panel-empty-hint">
          粘贴或输入 URL 打开网页。AI 可通过「浏览器操作」插件点击、输入与截图。
        </p>
        {onOpenLocalFile || onOpenLocalFolder ? (
          <div className="browser-panel-empty-actions">
            {onOpenLocalFile ? (
              <button type="button" className="browser-panel-empty-btn" onClick={onOpenLocalFile}>
                打开本地文件
              </button>
            ) : null}
            {onOpenLocalFolder ? (
              <button type="button" className="browser-panel-empty-btn" onClick={onOpenLocalFolder}>
                打开本地目录
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  )
}

/** Skip all-white screencast frames that appear during screenshot capture. */
function isMostlyBlankImage(dataUrl: string): Promise<boolean> {
  return new Promise((resolve) => {
    const raw = String(dataUrl || '').trim()
    if (!raw) {
      resolve(true)
      return
    }
    const img = new Image()
    img.decoding = 'async'
    img.onload = () => {
      try {
        const w = Math.min(24, Math.max(1, img.naturalWidth))
        const h = Math.min(24, Math.max(1, img.naturalHeight))
        const canvas = document.createElement('canvas')
        canvas.width = w
        canvas.height = h
        const ctx = canvas.getContext('2d')
        if (!ctx) {
          resolve(false)
          return
        }
        ctx.drawImage(img, 0, 0, w, h)
        const { data } = ctx.getImageData(0, 0, w, h)
        let bright = 0
        const total = w * h
        for (let i = 0; i < data.length; i += 4) {
          const r = data[i] ?? 0
          const g = data[i + 1] ?? 0
          const b = data[i + 2] ?? 0
          if (r > 245 && g > 245 && b > 245) bright += 1
        }
        resolve(bright / total > 0.9)
      } catch {
        resolve(false)
      }
    }
    img.onerror = () => resolve(false)
    img.src = raw
  })
}

function BrowserChromeBar({
  pageUrl,
  refreshBusy,
  canRefresh,
  zoom,
  liveZoomPercent,
  zoomVisible,
  viewportBusy,
  viewport,
  onViewportSizeChange,
  onNavigate,
  onBack,
  onForward,
  canGoBack,
  canGoForward,
  navBusy,
  onZoomChange,
  onRefresh,
  isResponsiveMode,
  onToggleResponsiveMode,
  debugOpen,
  onToggleDebug,
}: {
  pageUrl?: string
  refreshBusy?: boolean
  canRefresh?: boolean
  zoom?: ZoomOption
  /** WebView2 当前 ZoomFactor，四舍五入成百分比。有值时下拉框显示它。 */
  liveZoomPercent?: number | null
  zoomVisible?: boolean
  viewportBusy?: boolean
  viewport?: BrowserViewportSize
  onViewportSizeChange?: (size: BrowserViewportSize) => void
  onNavigate?: (url: string) => void
  onBack?: () => void
  onForward?: () => void
  canGoBack?: boolean | null
  canGoForward?: boolean | null
  navBusy?: boolean
  onZoomChange?: (zoom: ZoomOption) => void
  onRefresh?: () => void
  isResponsiveMode?: boolean
  onToggleResponsiveMode?: () => void
  onClose: () => void
  debugOpen?: boolean
  onToggleDebug?: () => void
}) {
  const displayUrl = useMemo(() => formatDisplayUrl(pageUrl || ''), [pageUrl])
  const [urlDraft, setUrlDraft] = useState(displayUrl)
  const [urlEditing, setUrlEditing] = useState(false)
  // 修复：agent 导航后面板地址栏不跟随——pageUrl 变化时同步草稿（用户正在输入时不打断）
  useEffect(() => {
    if (!urlEditing) setUrlDraft(displayUrl)
  }, [displayUrl, urlEditing])
  const [moreOpen, setMoreOpen] = useState(false)
  // 原生 WebView2 盖在 HTML 之上，菜单打开时必须藏 HWND，否则下拉被网页挡住。
  useGlobalOverlayWhen(moreOpen, 'browser-chrome-more')
  const [dimWidth, setDimWidth] = useState<string>(
    viewport?.width ? String(viewport.width) : String(DEFAULT_BROWSER_VIEWPORT.width),
  )
  const [dimHeight, setDimHeight] = useState<string>(
    viewport?.height ? String(viewport.height) : String(DEFAULT_BROWSER_VIEWPORT.height),
  )
  useEffect(() => {
    setDimWidth(viewport?.width ? String(viewport.width) : String(DEFAULT_BROWSER_VIEWPORT.width))
    setDimHeight(viewport?.height ? String(viewport.height) : String(DEFAULT_BROWSER_VIEWPORT.height))
  }, [viewport?.width, viewport?.height])
  const commitDims = () => {
    if (!onViewportSizeChange) return
    const w = Math.min(3840, Math.max(320, Number.parseInt(dimWidth || '0', 10) || 0))
    const h = Math.min(2160, Math.max(320, Number.parseInt(dimHeight || '0', 10) || 0))
    if (!w || !h) return
    if (w === viewport?.width && h === viewport?.height) return
    onViewportSizeChange({ width: w, height: h })
  }
  const submitUrl = () => {
    const next = urlDraft.trim()
    if (!next) return
    // 地址栏展示态常省略协议；与完整 pageUrl / 展示态相等时视为刷新，避免把
    // http://127.0.0.1:8769 误导航成 https://127.0.0.1:8769。
    if (next === (pageUrl || '').trim() || next === displayUrl) {
      onRefresh?.()
      return
    }
    onNavigate?.(next)
  }

  return (
    <>
      <form
        className="browser-panel-toolbar"
        onSubmit={(e) => {
          e.preventDefault()
          submitUrl()
        }}
      >
        <button
          type="button"
          className="browser-panel-tb-btn"
          title="后退"
          aria-label="后退"
          disabled={navBusy || !onBack || canGoBack === false}
          onClick={() => onBack?.()}
        >
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="m15 18-6-6 6-6" /></svg>
        </button>
        <button
          type="button"
          className="browser-panel-tb-btn"
          title="前进"
          aria-label="前进"
          disabled={navBusy || !onForward || canGoForward === false}
          onClick={() => onForward?.()}
        >
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="m9 18 6-6-6-6" /></svg>
        </button>
        <button
          type="button"
          className={`browser-panel-tb-btn${refreshBusy ? ' is-busy' : ''}`}
          title="刷新"
          aria-label="刷新"
          disabled={!canRefresh || refreshBusy}
          onClick={onRefresh}
        >
          <RefreshIcon />
        </button>
        <input
          className="browser-panel-tb-url"
          value={urlDraft}
          placeholder="输入网址后回车"
          spellCheck={false}
          aria-label="地址栏"
          onFocus={() => setUrlEditing(true)}
          onBlur={() => setUrlEditing(false)}
          onChange={(e) => setUrlDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault()
              e.stopPropagation()
              submitUrl()
            } else if (e.key === 'Escape') {
              setUrlDraft(displayUrl)
            }
          }}
        />
        <button type="submit" style={{ display: 'none' }} />
        {zoomVisible || onZoomChange ? (
          <DropdownSelect
            className="browser-panel-zoom-dropdown"
            triggerClassName="browser-panel-zoom"
            variant="pill"
            placement="down"
            portal
            value={
              liveZoomPercent != null && Number.isFinite(liveZoomPercent)
                ? String(liveZoomPercent)
                : zoom || DEFAULT_EMBED_ZOOM
            }
            title="页面缩放，与内嵌网页的实际比例同步。Ctrl+滚轮或捏合也会改这里"
            aria-label="页面缩放"
            options={[
              ...(liveZoomPercent != null &&
              Number.isFinite(liveZoomPercent) &&
              !(ZOOM_OPTIONS as readonly string[]).includes(String(liveZoomPercent))
                ? [{ value: String(liveZoomPercent), label: `${liveZoomPercent}%` }]
                : []),
              ...ZOOM_OPTIONS.map((option) => ({
                value: option,
                label: option === 'fit' ? '适应窗口' : `${option}%`,
              })),
            ]}
            onChange={(raw) => {
              if ((ZOOM_OPTIONS as readonly string[]).includes(raw)) {
                onZoomChange?.(raw as ZoomOption)
              }
            }}
          />
        ) : null}
        <button
          type="button"
          className={`browser-panel-tb-btn${isResponsiveMode ? ' is-pressed is-secondary' : ''}`}
          title={isResponsiveMode ? '退出响应式视口' : '进入响应式视口'}
          aria-label={isResponsiveMode ? '退出响应式视口' : '进入响应式视口'}
          aria-pressed={Boolean(isResponsiveMode)}
          disabled={!onToggleResponsiveMode}
          onClick={() => onToggleResponsiveMode?.()}
        >
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M18 8V6a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h8" /><path d="M10 19v-3.96 3.15" /><path d="M7 19h5" /><rect width="6" height="10" x="16" y="12" rx="2" /></svg>
        </button>
        <button
          type="button"
          className={`browser-panel-tb-btn${moreOpen ? ' is-pressed' : ''}`}
          title="更多"
          aria-label="更多"
          aria-haspopup="menu"
          aria-expanded={moreOpen}
          onClick={() => setMoreOpen((v) => !v)}
        >
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden><circle cx="12" cy="12" r="1" /><circle cx="19" cy="12" r="1" /><circle cx="5" cy="12" r="1" /></svg>
        </button>
        {moreOpen ? (
          <>
            <div className="browser-panel-menu-backdrop" onClick={() => setMoreOpen(false)} aria-hidden="true"></div>
            <div className="browser-panel-menu" role="menu" aria-label="更多浏览器操作">
              {pageUrl && !pageUrl.startsWith('about:') ? (
                <a
                  className="browser-panel-menu-item"
                  href={pageUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  role="menuitem"
                  onClick={() => setMoreOpen(false)}
                >
                  <ExternalLinkIcon />
                  在系统浏览器打开
                </a>
              ) : (
                <button type="button" className="browser-panel-menu-item" role="menuitem" disabled>
                  <ExternalLinkIcon />
                  在系统浏览器打开
                </button>
              )}
              {onToggleDebug ? (
                <button
                  type="button"
                  className="browser-panel-menu-item"
                  role="menuitem"
                  aria-pressed={debugOpen}
                  onClick={() => {
                    onToggleDebug()
                    setMoreOpen(false)
                  }}
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="m8 8-4 4 4 4" /><path d="m16 8 4 4-4 4" /><path d="m13 5-2 14" /></svg>
                  调试日志{debugOpen ? '（开）' : ''}
                </button>
              ) : null}
            </div>
          </>
        ) : null}
      </form>
      {isResponsiveMode ? (
        <div className="browser-panel-toolbar-sub" aria-label="响应式视口">
          <input
            className="browser-panel-viewport-dim"
            inputMode="numeric"
            aria-label="视口宽度"
            value={dimWidth}
            disabled={viewportBusy || !onViewportSizeChange}
            onChange={(e) => setDimWidth(e.target.value.replace(/[^0-9]/g, ''))}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault()
                commitDims()
              }
            }}
            onBlur={commitDims}
          />
          <span className="browser-panel-viewport-dim-x" aria-hidden>
            ×
          </span>
          <input
            className="browser-panel-viewport-dim"
            inputMode="numeric"
            aria-label="视口高度"
            value={dimHeight}
            disabled={viewportBusy || !onViewportSizeChange}
            onChange={(e) => setDimHeight(e.target.value.replace(/[^0-9]/g, ''))}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault()
                commitDims()
              }
            }}
            onBlur={commitDims}
          />
        </div>
      ) : null}
    </>
  )
}

let lastRegionLogAt = 0
let lastRegionKey = ''
let lastCoordsConsoleAt = 0
let lastCoordsPhase = ''

/** 小V dock 面板左缘（CSS）。HWND 右缘必须 < 此值，否则会盖住小V。 */
function xmDockClipRightCss(): number {
  try {
    if (!document.documentElement.classList.contains('is-xm-docked')) {
      return window.innerWidth || 0
    }
    // 实测面板：dock 是 `right:10px`，不能只用 --xm-dock-width（那是按 right:0 算的，会偏进小V）。
    // 让出量要覆盖：resize 条(left:-4/宽8)、阴影、dpr 取整误差。
    const dockGap = 18
    const panel = document.querySelector('.xm-panel.xm-panel--dock')
    if (panel instanceof HTMLElement) {
      const left = panel.getBoundingClientRect().left
      if (left >= 80) {
        return Math.max(120, Math.floor(left) - dockGap)
      }
    }
    const raw = getComputedStyle(document.documentElement).getPropertyValue('--xm-dock-width').trim()
    const dockW = Number.parseFloat(raw)
    const w = Number.isFinite(dockW) && dockW >= 200 ? dockW : 400
    // margin-right = dock+20，面板 right:10 → 内容区右缘约 vw-dock-20
    return Math.max(120, Math.floor((window.innerWidth || 0) - w - 20) - dockGap)
  } catch {
    return window.innerWidth || 0
  }
}

/** 主窗标题拖拽区底边。子 HWND 的 y 绝不能小于它，否则双击还原被原生窗吞掉。 */
function chromeFloorY(): number {
  try {
    const nodes = document.querySelectorAll<HTMLElement>('[data-tauri-drag-region]')
    let floor = 0
    // 只认「顶栏」高度的拖拽区。小V 语音域曾把整栏挂 drag-region，bottom≈整窗，
    // 会被当成地板 → y 压到底、height 塌成 80，右侧浏览器错位成一条缝。
    const maxChromeH = 120
    nodes.forEach((el) => {
      const b = el.getBoundingClientRect()
      if (b.width < 8 || b.height < 8) return
      if (b.height > maxChromeH) return
      if (b.top > maxChromeH) return
      if (b.bottom > floor) floor = b.bottom
    })
    if (floor >= 24) return Math.ceil(floor)
  } catch {
    /* ignore */
  }
  return 48
}

function readEmbedBounds(el: HTMLElement | null, opts?: { forceRegionLog?: boolean }) {
  if (!el) return null
  const rect = el.getBoundingClientRect()
  if (rect.width < 8 || rect.height < 8) return null
  // 槽位坐标 = getBoundingClientRect，和主窗口客户区同一套像素。
  // 不要再乘 devicePixelRatio。实测 dpr=1.75 时 CSS 槽位已是 (894,97 532x706)，
  // 乘完变成 (1565,169 932x1236)，主客户区只有约 1440x810，窗口被推到主窗口外面。
  const dpr = window.devicePixelRatio || 1
  // 主窗 set_webview_zoom（界面缩放）是 WebView2 ZoomFactor：嵌套 HWND 不在缩放树里。
  // DOM 矩形常仍是未缩放 CSS；把四角乘上界面缩放，to_client_px 再用未缩放 viewport → 物理≈css·z·dpr。
  const uiZoom = getUiZoom() || 1
  const vw = Math.max(8, window.innerWidth || rect.width)
  const vh = Math.max(8, window.innerHeight || rect.height)
  // 小V dock：按面板真实 left 裁右缘。槽位 DOM 有时仍伸进 dock，HWND 又在最上，会盖住小V。
  const maxRight = Math.max(120, Math.min(vw, xmDockClipRightCss()) * uiZoom)
  let zx = Math.max(0, Math.min(rect.left * uiZoom, maxRight - 120))
  let zy = Math.max(0, Math.min(rect.top * uiZoom, vh - 80))
  let zw = Math.min(rect.width * uiZoom, maxRight - zx)
  let zh = Math.min(rect.height * uiZoom, vh - zy)
  // 右栏外壳有 1px 左边线，拖拽条还用负边距压进面板约 3px。
  // 原生 HWND 在所有 HTML 之上，贴齐槽位左缘就会盖住这条分隔线。
  // 左侧让出 4px，窗口才和「框定区域」重合，分隔线留在外面。
  const insetLeft = 4
  // 有小V 时右侧再收 2px，避免 round/dpr 把右缘顶进 dock
  const insetRight = maxRight < vw - 1 ? 2 : 0
  const floor = Math.ceil(chromeFloorY() * uiZoom)
  let y = Math.round(zy)
  let height = Math.round(zh)
  // 顶栏地板：最大化后槽位若顶到标题条，把 y 压下来并缩短高度，保住双击还原。
  if (y < floor) {
    height = Math.max(80, height - (floor - y))
    y = floor
  }
  const x = Math.round(zx) + insetLeft
  // dock 场景用 floor，防止 width 四舍五入多 1px × dpr 盖住小V
  const widthRaw = (insetRight ? Math.floor(zw) : Math.round(zw)) - insetLeft - insetRight
  const bounds = {
    x,
    y,
    width: Math.max(120, Math.min(widthRaw, Math.floor(maxRight) - x)),
    height: Math.max(80, height),
    // Rust 用主窗口客户区像素 / 这个视口，把 CSS 槽位换成 SetWindowPos 坐标。
    // 视口故意不乘 uiZoom：坐标已乘过，scale = iw/viewport 只承担 dpr。
    viewportWidth: Math.round(vw),
    viewportHeight: Math.round(vh),
  }
  const key = `${bounds.x},${bounds.y},${bounds.width},${bounds.height}`
  const now = Date.now()
  // 区域日志默认很安静；只有 force 或坐标变了且间隔够长才打。
  if (opts?.forceRegionLog || (key !== lastRegionKey && now - lastRegionLogAt > 1200)) {
    lastRegionKey = key
    lastRegionLogAt = now
    const msg =
      `[右侧区域] css=(${bounds.x},${bounds.y} ${bounds.width}x${bounds.height}) ` +
      `dpr=${dpr} uiZoom=${uiZoom} viewport=(${bounds.viewportWidth}x${bounds.viewportHeight})`
    dbgLog(`[browser-embed] ${msg}`)
  }
  return bounds
}

/** 控制台对照：① HTML→物理 vs ② WebView 客户区（同一套物理像素）。过滤 `[embed对比]`。 */
async function logEmbedCompare(
  reason: string,
  slotEl: HTMLElement | null,
  bounds: {
    x: number
    y: number
    width: number
    height: number
    viewportWidth?: number
    viewportHeight?: number
  } | null,
  opts?: { onlyIfMisaligned?: boolean },
): Promise<boolean> {
  const raw = slotEl?.getBoundingClientRect()
  const probe = await browserEmbedProbeCoords(NATIVE_EMBED_THREAD_ID)
  if (!probe) {
    if (!opts?.onlyIfMisaligned) {
      console.warn(`%c[embed对比] ${reason} → 无 WebView`, 'color:#f59e0b;font-weight:bold')
      console.warn('  ②WebView(原生) (读不到 — 窗口可能未创建/已销毁)')
      if (bounds) {
        console.warn(
          `  槽位上报 css=(${bounds.x},${bounds.y} ${bounds.width}x${bounds.height}) viewport=(${bounds.viewportWidth}x${bounds.viewportHeight})`,
        )
      }
      blog(
        'warn',
        `[embed对比] ${reason} → 无 WebView css=${
          bounds
            ? `(${bounds.x},${bounds.y} ${bounds.width}x${bounds.height})`
            : '(无)'
        } viewport=(${bounds?.viewportWidth || 0}x${bounds?.viewportHeight || 0}) dpr=${window.devicePixelRatio || 1}`,
      )
    }
    return false
  }
  const wc = probe.webviewClient
  const mw = probe.mainClient?.w || 0
  const mh = probe.mainClient?.h || 0
  const vw = Math.max(8, bounds?.viewportWidth || window.innerWidth || 1)
  const vh = Math.max(8, bounds?.viewportHeight || window.innerHeight || 1)
  const dpr = window.devicePixelRatio || 1
  const uiZoom = getUiZoom() || 1
  // 与 Rust to_client_px 同一口径：physical = css * (mainInner / viewport)
  const sx = mw > 8 ? mw / vw : dpr
  const sy = mh > 8 ? mh / vh : sx
  const htmlPhys = bounds
    ? {
        x: bounds.x * sx,
        y: bounds.y * sy,
        w: bounds.width * sx,
        h: bounds.height * sy,
      }
    : null
  const dx = htmlPhys ? Math.round(wc.x - htmlPhys.x) : 0
  const dy = htmlPhys ? Math.round(wc.y - htmlPhys.y) : 0
  const dw = htmlPhys ? Math.round(wc.w - htmlPhys.w) : 0
  const dh = htmlPhys ? Math.round(wc.h - htmlPhys.h) : 0
  const ok =
    !!htmlPhys &&
    Math.abs(dx) <= 20 &&
    Math.abs(dy) <= 20 &&
    Math.abs(dw) <= 36 &&
    Math.abs(dh) <= 36
  if (opts?.onlyIfMisaligned && ok) return true

  const place = currentEmbedPlacement()
  const rawCss = raw
    ? `(${Math.round(raw.left)},${Math.round(raw.top)} ${Math.round(raw.width)}x${Math.round(raw.height)})`
    : '(无)'
  const slotCss = bounds
    ? `(${bounds.x},${bounds.y} ${bounds.width}x${bounds.height})`
    : '(无)'
  const physStr = htmlPhys
    ? `(${Math.round(htmlPhys.x)},${Math.round(htmlPhys.y)} ${Math.round(htmlPhys.w)}x${Math.round(htmlPhys.h)})`
    : '(无)'
  const last = probe.lastSlot
  const lastStr = last
    ? `(${Math.round(last.x)},${Math.round(last.y)} ${Math.round(last.w)}x${Math.round(last.h)})`
    : '(无)'
  const title = `[embed对比] ${reason} → ${ok ? '对齐' : '错位!!!'}`
  const style = ok ? 'color:#38bdf8;font-weight:bold' : 'color:#f43f5e;font-weight:bold;font-size:13px'
  const log = ok ? console.log.bind(console) : console.warn.bind(console)
  log(`%c${title}`, style)
  log(`  ①DOM raw css=${rawCss}`)
  log(`  ①槽位上报 css=${slotCss} → 物理≈${physStr}  scale=(${sx.toFixed(3)},${sy.toFixed(3)}) dpr=${dpr} uiZoom=${uiZoom}`)
  log(
    `  ②WebView 物理 client=(${Math.round(wc.x)},${Math.round(wc.y)} ${Math.round(wc.w)}x${Math.round(wc.h)}) ` +
      `screen=(${Math.round(probe.webviewScreen.x)},${Math.round(probe.webviewScreen.y)} ${Math.round(probe.webviewScreen.w)}x${Math.round(probe.webviewScreen.h)})`,
  )
  log(`  Δ(②−①) = (${dx},${dy}) sizeΔ=(${dw},${dh})`)
  if (!ok) {
    blog(
      'warn',
      `[embed对比] ${reason} → 错位 Δ=(${dx},${dy}) sizeΔ=(${dw},${dh}) ` +
        `css=${slotCss} phys=${physStr} wv=(${Math.round(wc.x)},${Math.round(wc.y)} ${Math.round(wc.w)}x${Math.round(wc.h)}) ` +
        `dpr=${dpr} scale=(${sx.toFixed(3)},${sy.toFixed(3)}) uiZoom=${uiZoom} ` +
        `mainClient=(${Math.round(mw)}x${Math.round(mh)}) viewport=(${Math.round(vw)}x${Math.round(vh)}) ` +
        `parked=${probe.parked} visible=${probe.visible} lastSlot=${lastStr}`,
    )
    blogTimeline(
      '窗口贴位',
      `错位 reason=${reason} Δ=(${dx},${dy}) sizeΔ=(${dw},${dh}) css=${slotCss} phys=${physStr} dpr=${dpr}`,
      'warn',
    )
    log(
      `  ③Rust lastSlot=${lastStr}  mainClient=(${Math.round(mw)}x${Math.round(mh)}) viewport=(${Math.round(vw)}x${Math.round(vh)})`,
    )
    log(
      `  ③gate stage=${place.stageId || '(hide)'} epoch=${getEmbedGateEpoch()} ` +
        `parked=${probe.parked} visible=${probe.visible} kind=${probe.kind} overlay=${place.overlayDepth}`,
    )
    log('  坐标摘要', {
      reason,
      slotCss: bounds
        ? { x: bounds.x, y: bounds.y, w: bounds.width, h: bounds.height }
        : null,
      htmlPhys: htmlPhys
        ? {
            x: Math.round(htmlPhys.x),
            y: Math.round(htmlPhys.y),
            w: Math.round(htmlPhys.w),
            h: Math.round(htmlPhys.h),
          }
        : null,
      webviewClient: {
        x: Math.round(wc.x),
        y: Math.round(wc.y),
        w: Math.round(wc.w),
        h: Math.round(wc.h),
      },
      delta: { x: dx, y: dy, w: dw, h: dh },
      lastSlot: last
        ? { x: Math.round(last.x), y: Math.round(last.y), w: Math.round(last.w), h: Math.round(last.h) }
        : null,
      parked: probe.parked,
      visible: probe.visible,
    })
  }
  return ok
}

async function waitForEmbedBounds(el: HTMLElement | null, timeoutMs = 2400) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const bounds = readEmbedBounds(el)
    if (bounds) return bounds
    await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
  }
  return readEmbedBounds(el)
}

function BrowserEmbedHost({
  isOpen,
  surfaceActive,
  stageId,
  threadId,
  pageUrl,
  onReady,
  onFailed,
}: {
  isOpen: boolean
  /** 右栏当前标签是否是这一页。显隐由 browser-embed-surface 决定，这里只在前台时上报槽位。 */
  surfaceActive: boolean
  stageId: string
  threadId: string
  pageUrl?: string
  onReady?: () => void
  onFailed?: (message: string) => void
}) {
  const slotRef = useRef<HTMLDivElement>(null)
  const [ready, setReady] = useState(false)
  const [error, setError] = useState('')
  // Guards against remount churn: `pageUrl` changes on every agent navigation and
  // `syncBounds` identity can drift, but neither should tear down a mount that is
  // already in flight. Only a different thread genuinely needs a fresh mount.
  const mountedThreadRef = useRef('')
  const readyRef = useRef(false)

  const surfaceActiveRef = useRef(surfaceActive)
  surfaceActiveRef.current = surfaceActive
  const pageUrlRef = useRef(pageUrl)
  pageUrlRef.current = pageUrl
  const threadIdRef = useRef(threadId)
  threadIdRef.current = threadId
  const onReadyRef = useRef(onReady)
  onReadyRef.current = onReady
  const onFailedRef = useRef(onFailed)
  onFailedRef.current = onFailed
  const syncBoundsRef = useRef<() => Promise<void>>(async () => {})

  const stageIdRef = useRef(stageId)
  stageIdRef.current = stageId

  const syncBounds = useCallback(async (force = false) => {
    if (!surfaceActiveRef.current || !isOpen) return
    const bounds = readEmbedBounds(slotRef.current)
    if (!bounds) return
    const started = performance.now()
    // Soft-decouple: bounds sync never re-navigates — agent/CDP owns the URL.
    reportEmbedSlot(stageIdRef.current, bounds, { force })
    const elapsed = Math.round(performance.now() - started)
    if (elapsed >= 200) {
      console.warn(
        `[browser-embed] STALL setBounds ${elapsed}ms slot=(${Math.round(bounds.x)},${Math.round(bounds.y)} ${Math.round(bounds.width)}x${Math.round(bounds.height)})`,
      )
    }
  }, [isOpen])
  syncBoundsRef.current = () => syncBounds(true)

  // Chrome-ack latch only: which pageUrl the FE has acknowledged for the address
  // bar / pageUrl effect. Does NOT mean HWND finished loading that URL — agent
  // CDP owns real navigation (soft-decouple). Never use this as "already loaded".
  const lastNavigatedRef = useRef('')

  useLayoutEffect(() => {
    let cancelled = false
    const tid = String(threadId || '').trim()
    dbgLog(
      `[browser-embed] effect enter isOpen=${isOpen} tid=${tid || '(empty)'} ` +
        `mountedRef=${mountedThreadRef.current || '(empty)'} ready=${readyRef.current}`,
    )
    if (!isOpen || !tid) {
      requestAnimationFrame(() => {
        if (!cancelled) {
          dbgLog(`[browser-embed] effect idle-reset isOpen=${isOpen} tid=${tid || '(empty)'}`)
          setReady(false)
          readyRef.current = false
          setError('')
        }
      })
      return
    }
    // Already successfully mounted for this thread — do not recreate.
    // 切签回来 surfaceActive 变 true 时仍要贴位：否则 HWND 停在 park，页面「看不见」。
    if (mountedThreadRef.current === tid && readyRef.current) {
      dbgLog(
        `[browser-embed] effect skip (already ready) tid=${tid} surfaceActive=${surfaceActive}`,
      )
      if (surfaceActive) {
        void syncBoundsRef.current()
        window.setTimeout(() => void syncBoundsRef.current(), 80)
        window.setTimeout(() => void syncBoundsRef.current(), 250)
      }
      return
    }
    // In-flight for this thread (Strict Mode / short re-entry): let it finish.
    if (mountedThreadRef.current === tid) {
      dbgLog(`[browser-embed] effect skip (already mounting) tid=${tid}`)
      return
    }
    mountedThreadRef.current = tid
    dbgLog(`[browser-embed] effect start mount tid=${tid}`)

    const failMount = (message: string, userError: string) => {
      if (mountedThreadRef.current === tid) mountedThreadRef.current = ''
      if (cancelled) return
      blogTimeline(
        '失败',
        `窗口贴位失败 线程=${tid} 原因=${message} 界面提示=${userError}`,
      )
      setError(userError)
      onFailedRef.current?.(message)
    }

    const finishReady = () => {
      // HWND already exists after upsert — always claim the slot even if this
      // effect instance was cleaned up (React Strict Mode / prop churn). Leaving
      // ready=false here is what made the 10s iframe steal the surface while
      // CDP kept driving the unmanaged popup.
      setError('')
      setReady(true)
      readyRef.current = true
      blogTimeline(
        '窗口贴位',
        `面板挂载完成 线程=${tid} 地址栏=${pageUrlRef.current || '(无)'}（槽位已显示；真正出字看「页面内容就绪」）`,
      )
      onReadyRef.current?.()
      void syncBoundsRef.current()
      for (const delay of [300, 1000, 3000]) {
        window.setTimeout(() => {
          void syncBoundsRef.current()
        }, delay)
      }
    }

    const mount = async () => {
      // 后台标签也 force-mount，但绝不能抢 HWND（否则新标签 blank 会被旧标签 URL 顶掉）。
      if (!surfaceActiveRef.current) {
        dbgLog(`[browser-embed] effect skip mount (inactive) tid=${tid} stage=${stageIdRef.current}`)
        return
      }
      const supported = await browserEmbedSupported()
      const pageUrlNow = pageUrlRef.current
      dbgLog(`[browser-embed] supported=${supported} tid=${tid} pageUrl=${pageUrlNow || '(none)'}`)
      if (!supported) {
        dbgWarn(`[browser-embed] unsupported in this runtime thread=${tid}`)
        failMount('embed unsupported', '当前环境不支持内嵌浏览器')
        return
      }
      const settleStart = Date.now()
      while (Date.now() - settleStart < 5000) {
        const b = readEmbedBounds(slotRef.current)
        if (b && b.width >= 320 && b.height >= 220) break
        await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
        if (cancelled && !readyRef.current) {
          // Cleared latch below in cleanup; abort before creating a HWND.
          return
        }
        if (!surfaceActiveRef.current) return
      }
      if (!surfaceActiveRef.current) return
      const bounds = await waitForEmbedBounds(slotRef.current)
      if (!bounds) {
        dbgWarn(`[browser-embed] slot has no layout box yet thread=${tid}`)
        failMount('embed bounds unavailable', '浏览器区域尚未就绪')
        return
      }
      const boundsLogged = readEmbedBounds(slotRef.current, { forceRegionLog: true }) || bounds
      // Soft-decouple: mount never navigates. Agent CDP owns Page.navigate;
      // passing url here (when exists-check flaked false) rebuilt HWND mid-settle
      // → guest-poll timeout (~8–17s). Place/create blank only; chrome URL is sync.
      const hwndReady = await browserEmbedExists(tid)
      dbgLog(
        `[browser-embed] upsert thread=${tid} bounds=${JSON.stringify(boundsLogged)} ` +
          `hwndReady=${hwndReady} placeOnly=true url=${pageUrlNow || '(none)'}`,
      )
      // HMR / 冷启动时 create 常超时一次，但 HWND 晚几百 ms 才就绪；一次失败就
      // embedFailed 会逼用户关再开。对齐 Rust late-ok：多试几次再认输。
      let info: Awaited<ReturnType<typeof ensureNativeEmbed>> = null
      for (let attempt = 1; attempt <= 3; attempt++) {
        if (cancelled && !readyRef.current) return
        if (!surfaceActiveRef.current) return
        info = await ensureNativeEmbed({
          placeOnly: true,
          slot: bounds,
          stageId: stageIdRef.current,
          reason: attempt === 1 ? 'panel-mount' : `panel-mount-retry-${attempt}`,
        })
        dbgLog(
          `[browser-embed] upsert done attempt=${attempt} cdpUrl=${info?.cdpUrl ? 'OK' : 'MISSING'} label=${info?.webviewLabel || '-'}`,
        )
        if (info?.cdpUrl) break
        // 超时后窗口可能刚建好：先问 exists，再等一把再 ensure。
        const late = await browserEmbedExists(tid)
        dbgWarn(
          `[browser-embed] upsert miss attempt=${attempt} lateExists=${late} thread=${tid}`,
        )
        if (attempt < 3) {
          await new Promise<void>((r) => window.setTimeout(r, 400 * attempt))
        }
      }
      if (!info?.cdpUrl) {
        dbgWarn(`[browser-embed] upsert returned no cdpUrl thread=${tid} info=${JSON.stringify(info)}`)
        failMount('embed upsert failed', '内嵌浏览器启动失败')
        return
      }
      dbgLog(`[browser-embed] cdp ready thread=${tid} label=${info.webviewLabel}`)
      const ok = await registerBrowserEmbedCdp(tid, info.cdpUrl)
      dbgLog(`[browser-embed] cdp register ok=${ok} url=${info.cdpUrl.slice(0, 60)}`)
      if (!ok) {
        dbgWarn(`[browser-embed] cdp register rejected by backend thread=${tid}`)
        failMount('embed cdp register failed', '无法注册浏览器 CDP')
        return
      }
      // Soft-decouple mount leaves HWND on boot blank; chrome URL alone never loads.
      // Seed one real navigate when the panel opened with an http(s) address
      // (web-embed / address bar). Without this, refresh only reloads about:blank.
      const seedUrl = String(pageUrlRef.current || pageUrlNow || '').trim()
      if (
        seedUrl &&
        isNavigableBrowserUrl(seedUrl) &&
        !seedUrl.startsWith('about:') &&
        !/\/browser-embed\/blank(?:\?|#|$)/i.test(seedUrl)
      ) {
        markUserNavigateIntent(seedUrl)
        dbgLog(`[browser-embed] seed navigate after placeOnly url=${seedUrl}`)
        await ensureNativeEmbed({
          url: seedUrl,
          stageId: stageIdRef.current,
          reason: 'panel-mount-seed',
          replace: true,
        })
        lastNavigatedRef.current = seedUrl
      } else if (pageUrlNow) {
        // Chrome-ack only when there is nothing safe to seed.
        lastNavigatedRef.current = pageUrlNow
      }
      dbgLog(`[browser-embed] ready thread=${tid}`)
      if (!surfaceActiveRef.current) return
      finishReady()
    }

    void mount()
    return () => {
      cancelled = true
      // Drop the "already mounting" latch when ready never arrived, so the next
      // effect run (Strict Mode remount) can retry instead of skipping forever.
      if (!readyRef.current && mountedThreadRef.current === tid) {
        mountedThreadRef.current = ''
        dbgLog(`[browser-embed] effect cleanup cleared mount latch tid=${tid}`)
      }
    }
    // surfaceActive：后台 force-mount 时跳过抢 HWND；切到前台后再真正 upsert。
  }, [isOpen, threadId, surfaceActive])

  // Soft-decouple: pageUrl from agent/getState is chrome-only. HWND navigation
  // is owned by CDP (agent) or explicit user actions (address bar → engine
  // navigate, back/forward / tab switch → ensureNativeEmbed). Never upsert-
  // navigate here — that double-loaded every agent goto. lastNavigatedRef is
  // chrome-ack only (not proof the WebView loaded the URL).
  useEffect(() => {
    if (!ready) return
    const next = String(pageUrl || '').trim()
    if (!next) return
    if (next === lastNavigatedRef.current || isSameBrowserLoad(next, lastNavigatedRef.current)) {
      lastNavigatedRef.current = next
      return
    }
    if (!isNavigableBrowserUrl(next)) {
      lastNavigatedRef.current = next
      return
    }
    if (isUserNavigateIntent(next)) {
      // User already drove HWND via sendBrowserCommand / ensureNativeEmbed;
      // only sync the latch so we do not treat the next agent sync as new.
      lastNavigatedRef.current = next
      dbgLog(`[browser-embed] pageUrl follow (user intent) url=${next}`)
      return
    }
    lastNavigatedRef.current = next
    dbgLog(`[browser-embed] pageUrl follow (agent/chrome-only) url=${next}`)
  }, [ready, threadId, pageUrl])

  useEffect(() => {
    if (!ready || !isOpen || !surfaceActive) return
    // 切签后槽位可能刚从 hidden 恢复，连贴几次避免和 ensure 竞态丢显影。
    void syncBounds()
    const t1 = window.setTimeout(() => void syncBoundsRef.current(), 50)
    const t2 = window.setTimeout(() => void syncBoundsRef.current(), 200)
    const t3 = window.setTimeout(() => void syncBoundsRef.current(), 500)
    return () => {
      window.clearTimeout(t1)
      window.clearTimeout(t2)
      window.clearTimeout(t3)
    }
  }, [surfaceActive, ready, isOpen, syncBounds])

  // 显隐不在这里做。browser-embed-surface 看到激活页离开浏览器 id 就会隐藏。
  useEffect(() => {
    const onGate = (ev: Event) => {
      const detail = (ev as CustomEvent<{ show?: boolean; id?: string }>).detail
      if (!detail?.show) return
      if (detail.id && detail.id !== stageIdRef.current) return
      if (!surfaceActiveRef.current) return
      dbgLog(`[browser-embed] gate show id=${detail.id || '(none)'} → sync bounds`)
      void syncBoundsRef.current()
      window.setTimeout(() => void syncBoundsRef.current(), 80)
      window.setTimeout(() => void syncBoundsRef.current(), 250)
    }
    window.addEventListener('browser-embed-gate', onGate)
    return () => window.removeEventListener('browser-embed-gate', onGate)
  }, [])

  useEffect(() => {
    if (!isOpen || !ready || !surfaceActive) return
    // 四角绑定：槽位 getBoundingClientRect 一变就 force 贴 HWND。
    // ResizeObserver 只在尺寸变时响，最大化/侧栏/界面缩放常是「晚一拍」或只平移，
    // 所以前台时用 rAF 持续对四角；事件只负责立刻唤醒，不替代轮询。
    let lastKey = ''
    let raf = 0
    let settleTimers: number[] = []
    /** reportEmbedSlot.then 里排的 :after 对比；wake 必须清掉，否则旧 mount 闭包 bounds 假报警。 */
    let afterCompareTimers: number[] = []
    let lastIpcAt = 0
    /** set_bounds 因主窗拖动/最大化被 defer 时退避，避免每帧打 IPC。 */
    let backoffUntil = 0
    let lastCompareAt = 0
    let compareInflight = false
    /** 每次 applyCorners 自增；过期 IPC 回调不得锁 lastKey / 排 :after。 */
    let applyGen = 0

    const clearSettles = () => {
      for (const t of settleTimers) window.clearTimeout(t)
      settleTimers = []
      for (const t of afterCompareTimers) window.clearTimeout(t)
      afterCompareTimers = []
    }

    const dumpCompare = (
      reason: string,
      bounds: ReturnType<typeof readEmbedBounds>,
      opts?: { force?: boolean; onlyIfMisaligned?: boolean },
    ) => {
      const now = performance.now()
      const isNoise = /^(raf|resize-observer|tick)/.test(reason)
      const isSettle = /\+\d+ms$/.test(reason) || /settle/i.test(reason)
      // 对齐时：≥2s 一条，settle 静默。错位时：settle 也打（onlyIfMisaligned），方便抓语音退出/切图。
      if (compareInflight) return
      if (isNoise) return
      if (!opts?.force && !opts?.onlyIfMisaligned && now - lastCompareAt < 2000) return
      if (isSettle && !opts?.force && !opts?.onlyIfMisaligned) return
      if (!opts?.onlyIfMisaligned) lastCompareAt = now
      compareInflight = true
      void logEmbedCompare(reason, slotRef.current, bounds, {
        onlyIfMisaligned: opts?.onlyIfMisaligned === true,
      })
        .then((aligned) => {
          if (!aligned) lastCompareAt = performance.now()
        })
        .finally(() => {
          compareInflight = false
        })
    }

    // 【self-evolution-bot · 2026-12-06 · 第147轮 · 模型:deepseek-v4.1-flash】
    // 贴位链路取证：applyCorners 原有 5 条静默 early-return，现网只能看到 Rust 侧
    // SCALE/REGION，分不清「ui-zoom-change 没送到」和「送到了但被 skip」。这里按
    // (reason,stage) 去重 + 300ms 限流，rAF 的 raf/tick 一律不打，避免刷屏。
    const lastTraceAt = new Map<string, number>()
    const traceEmbed = (reason: string, stage: string, detail = '') => {
      if (/^(raf|tick)/.test(reason)) return
      const k = `${reason}|${stage}`
      const now = performance.now()
      if (now - (lastTraceAt.get(k) || 0) < 300) return
      lastTraceAt.set(k, now)
      blog(
        'info',
        `[embed贴位] ${stage} reason=${reason} uiZoom=${getUiZoom() || 1} ${detail}`.trim(),
      )
    }

    const applyCorners = (force = false, reason = 'tick', withCompare = false) => {
      if (!surfaceActiveRef.current) {
        traceEmbed(reason, 'skip-surface', `force=${force}`)
        return
      }
      // Model/dropdown overlays bump overlayDepth; do not fight park with rAF setBounds.
      if (getGlobalOverlayDepth() > 0) {
        traceEmbed(reason, 'skip-overlay', `depth=${getGlobalOverlayDepth()} force=${force}`)
        return
      }
      const bounds = readEmbedBounds(slotRef.current)
      if (!bounds) {
        traceEmbed(reason, 'skip-nobounds', `force=${force} slot=${!!slotRef.current}`)
        return
      }
      const key =
        `${bounds.x},${bounds.y},${bounds.width}x${bounds.height}:` +
        `${bounds.viewportWidth}x${bounds.viewportHeight}`
      if (!force && key === lastKey) {
        traceEmbed(reason, 'skip-same-key', key)
        return
      }
      const now = performance.now()
      if (!force && now < backoffUntil) {
        traceEmbed(reason, 'skip-backoff', `left=${Math.round(backoffUntil - now)}ms`)
        return
      }
      if (!force && now - lastIpcAt < 32) {
        traceEmbed(reason, 'skip-throttle', `dt=${Math.round(now - lastIpcAt)}ms`)
        return
      }
      traceEmbed(
        reason,
        'report',
        // raw = 未乘 uiZoom 的 getBoundingClientRect。若 uiZoom≠1 且 raw 已经等于
        // 终值（说明走的是 CSS zoom 回退），这里一眼就能看出重复计数。
        `key=${key} raw=${
          slotRef.current
            ? (() => {
                const r = slotRef.current.getBoundingClientRect()
                return `(${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)})`
              })()
            : '(none)'
        } force=${force}`,
      )
      lastIpcAt = now
      const gen = ++applyGen
      if (withCompare) {
        const isSettleStep = /\+\d+ms$/.test(reason)
        dumpCompare(reason, bounds, {
          force: /xw-voice|defer/i.test(reason) && !isSettleStep,
          onlyIfMisaligned: isSettleStep,
        })
      }
      // 只有贴位成功才锁 lastKey。最大化时 Moved 会 defer set_bounds 并返回 false，
      // 若此处先锁 key，HWND 停在旧左侧而右侧槽位已就位。
      void reportEmbedSlot(stageIdRef.current, bounds, { force: true }).then((ok) => {
        if (gen !== applyGen) return
        // 【self-evolution-bot · 2026-12-06 · 第147轮 · 模型:deepseek-v4.1-flash】
        // 回执终态：ok=false 是 Rust 侧 defer（拖动/最大化 grace），不是失败；两者要分开看。
        traceEmbed(reason, ok ? 'ipc-ok' : 'ipc-defer', `key=${key} gen=${gen}/${applyGen}`)
        if (ok) {
          lastKey = key
          backoffUntil = 0
          // 贴成功后再探一次：只在仍错位时打坐标（抓「IPC 成功但 HWND 没跟上」）。
          // 对比必须现读槽位，不能闭包本次 bounds——拖宽后旧矩形会假报 Δ几百。
          if (/xw-voice|dock|defer|mount|chat-layout/i.test(reason)) {
            afterCompareTimers.push(
              window.setTimeout(() => {
                if (gen !== applyGen) return
                const live = readEmbedBounds(slotRef.current)
                dumpCompare(`${reason}:after`, live, { onlyIfMisaligned: true })
              }, 120),
            )
          }
        } else {
          lastKey = ''
          backoffUntil = performance.now() + 220
          dumpCompare(`${reason}:defer`, bounds, { force: true })
        }
      })
    }

    const wake = (reason = 'wake') => {
      // 【self-evolution-bot · 2026-12-06 · 第147轮 · 模型:deepseek-v4.1-flash】
      // 事件送达点：与 [embed贴位] 串起来就能判定「ui-zoom-change 有没有到本组件」。
      traceEmbed(reason, 'wake-entry', `surface=${surfaceActiveRef.current}`)
      lastKey = ''
      backoffUntil = 0
      applyGen++
      clearSettles()
      const isDock = /dock|xm-dock/i.test(reason)
      // 语音全屏进/出会改整窗 flex（左 440 + 右铺满 ↔ 普通分栏），立刻量会吃到半布局，
      // HWND 停在语音态大矩形 → 日志 Δ≈-600；与 dock 一样等两帧再贴。
      const isVoiceChrome = /xw-voice/i.test(reason)
      const deferLayout = isDock || isVoiceChrome
      const start = () => {
        applyCorners(true, reason, true)
        const settles = deferLayout ? [160, 360, 640, 1200] : [80, 250, 700, 1400]
        for (const ms of settles) {
          // settle 步也带 compare：对齐静默，错位才打全套坐标
          settleTimers.push(
            window.setTimeout(() => applyCorners(true, `${reason}+${ms}ms`, true), ms),
          )
        }
      }
      if (deferLayout) {
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            settleTimers.push(window.setTimeout(start, 40))
          })
        })
      } else {
        start()
      }
    }

    const loop = () => {
      applyCorners(false, 'raf')
      raf = window.requestAnimationFrame(loop)
    }
    raf = window.requestAnimationFrame(loop)
    wake('mount')

    const onResize = () => wake('window-resize')
    const onUiZoom = () => wake('ui-zoom')
    const onLayoutChrome = (ev: Event) => {
      const reason = String((ev as CustomEvent<{ reason?: string }>).detail?.reason || 'layout-chrome')
      wake(reason)
    }
    const onVis = () => {
      if (document.visibilityState === 'visible') wake('visibility')
    }
    window.addEventListener('resize', onResize)
    window.addEventListener('ui-zoom-change', onUiZoom)
    // 小V / 侧栏 / 右栏拖宽统一走 layout-chrome（不再双听 xm-dock）。
    window.addEventListener('evopanel:layout-chrome', onLayoutChrome)
    document.addEventListener('visibilitychange', onVis)
    window.addEventListener('pageshow', onResize)
    const vv = window.visualViewport
    vv?.addEventListener('resize', onResize)
    vv?.addEventListener('scroll', onResize)

    // DPR / 系统缩放变化（跨显示器常见）
    let dprMql: MediaQueryList | null = null
    const bindDpr = () => {
      dprMql?.removeEventListener('change', onDpr)
      dprMql = window.matchMedia(`(resolution: ${window.devicePixelRatio}dppx)`)
      dprMql.addEventListener('change', onDpr)
    }
    const onDpr = () => {
      bindDpr()
      wake('dpr')
    }
    bindDpr()

    const ro =
      typeof ResizeObserver !== 'undefined'
        ? new ResizeObserver(() => {
            lastKey = ''
            applyCorners(true, 'resize-observer', false)
          })
        : null
    if (slotRef.current) ro?.observe(slotRef.current)
    const host = slotRef.current?.parentElement
    if (host) ro?.observe(host)
    const panelRoot = host?.closest('.browser-panel')
    if (panelRoot instanceof HTMLElement) ro?.observe(panelRoot)
    // 侧栏 / 主列 / 右栏：尺寸变了但槽位元素自身可能只平移
    for (const sel of ['#sidebar', '#main-col', '.react-chat-main-col', '.react-chat-right-stage-panel', '.chat-main']) {
      const el = document.querySelector(sel)
      if (el instanceof HTMLElement) ro?.observe(el)
    }

    // html / sidebar class（is-xm-docked、sidebar-collapsed）。不观察 style：
    // --xm-dock-width 拖宽时每帧变，会把 wake 打爆；拖宽已有 layout-chrome / RO。
    let moTimer = 0
    const mo =
      typeof MutationObserver !== 'undefined'
        ? new MutationObserver(() => {
            window.clearTimeout(moTimer)
            moTimer = window.setTimeout(() => wake('dom-class'), 40)
          })
        : null
    mo?.observe(document.documentElement, {
      attributes: true,
      // data-xw-voice：小V 语音全屏切布局时不是 class，也要立刻重贴 HWND
      attributeFilter: ['class', 'data-xw-voice'],
    })
    const sidebarEl = document.getElementById('sidebar')
    if (sidebarEl) {
      mo?.observe(sidebarEl, { attributes: true, attributeFilter: ['class'] })
    }

    let unlistenResync: (() => void) | undefined
    void import('@tauri-apps/api/event').then(async ({ listen }) => {
      unlistenResync = await listen<{ reason?: string }>('browser-embed-resync', (ev) => {
        const reason = String(ev.payload?.reason || 'native-resync')
        dbgLog(`[browser-embed] resync from native reason=${reason} → rebind corners`)
        wake(`native:${reason}`)
      })
    })

    return () => {
      window.cancelAnimationFrame(raf)
      clearSettles()
      window.removeEventListener('resize', onResize)
      window.removeEventListener('ui-zoom-change', onUiZoom)
      window.removeEventListener('evopanel:layout-chrome', onLayoutChrome)
      document.removeEventListener('visibilitychange', onVis)
      window.removeEventListener('pageshow', onResize)
      vv?.removeEventListener('resize', onResize)
      vv?.removeEventListener('scroll', onResize)
      dprMql?.removeEventListener('change', onDpr)
      window.clearTimeout(moTimer)
      ro?.disconnect()
      mo?.disconnect()
      unlistenResync?.()
    }
  }, [isOpen, ready, surfaceActive])

  // Rust 回传 WebView 实际屏幕矩形 → 控制台对照右侧区域
  useEffect(() => {
    if (!isOpen) return
    let cancelled = false
    let unlisten: (() => void) | undefined
    void (async () => {
      try {
        const { listen } = await import('@tauri-apps/api/event')
        if (cancelled) return
        const unlistenStall = await listen<{ message?: string }>('browser-embed-stall', (ev) => {
          const message = String(ev.payload?.message || '')
          if (!message) return
          console.warn(message)
        })
        const unlistenCoords = await listen<{
          phase?: string
          kind?: string
          slotClient?: { x: number; y: number; w: number; h: number }
          webviewScreen?: { x: number; y: number; w: number; h: number }
          expectScreen?: { x: number; y: number; w: number; h: number }
          delta?: { x: number; y: number }
          matchesSlot?: boolean
          fitsClient?: boolean
        }>('browser-embed-coords', (ev) => {
          const p = ev.payload || {}
          const phase = String(p.phase || '')
          const now = Date.now()
          // probe / set-bounds / follow 都很密：合并到 ≥1s，且对齐时只 dbg 不刷 console。
          if (now - lastCoordsConsoleAt < 1000 && lastCoordsPhase === phase) {
            return
          }
          lastCoordsConsoleAt = now
          lastCoordsPhase = phase
          const slot = p.slotClient
          const wv = p.webviewScreen
          const aligned = p.matchesSlot === true
          const line =
            `[embed对比] native:${phase || '?'} ` +
            (slot
              ? `槽位=(${Math.round(slot.x)},${Math.round(slot.y)} ${Math.round(slot.w)}x${Math.round(slot.h)}) `
              : '') +
            (wv
              ? `WebView=(${Math.round(wv.x)},${Math.round(wv.y)} ${Math.round(wv.w)}x${Math.round(wv.h)}) `
              : '') +
            (p.delta
              ? `Δ=(${Math.round(p.delta.x || 0)},${Math.round(p.delta.y || 0)}) ${aligned ? '对齐' : '错位!!!'}`
              : '')
          if (aligned) {
            dbgLog(line)
          } else {
            console.warn(line)
          }
        })
        unlisten = () => {
          unlistenStall()
          unlistenCoords()
        }
      } catch (err) {
        dbgWarn(`[browser-embed] coords listen failed ${String(err)}`)
      }
    })()
    return () => {
      cancelled = true
      unlisten?.()
    }
  }, [isOpen])

  useEffect(() => {
    if (isOpen) return
    const tid = String(threadId || '').trim()
    if (!tid) return
    void browserEmbedClose(tid)
    void clearBrowserEmbedCdp(tid)
    // Panel is gone: allow a future mount for this thread to run again.
    mountedThreadRef.current = ''
    readyRef.current = false
    // Defer state update to avoid cascading renders
    requestAnimationFrame(() => {
      setReady(false)
    })
  }, [isOpen, threadId])

  return (
    <div className="browser-panel-embed-host">
      <div ref={slotRef} className="browser-panel-embed-slot" aria-hidden />
      {!ready && !error ? (
        <span className="browser-panel-spinner-anchor" aria-hidden>
          <LiveSpinner />
        </span>
      ) : null}
      {error ? <p className="browser-panel-embed-error">{error}</p> : null}
    </div>
  )
}

function BrowserDebugLog() {
  const entries = useSyncExternalStore(subscribeBrowserDebug, getBrowserDebugSnapshot)
  const logRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const el = logRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [entries])

  if (!entries.length) {
    return (
      <div className="browser-panel-debug-empty">（暂无事件，触发浏览器工具后日志会显示在这里）</div>
    )
  }
  const formatTs = (ts: number) => {
    const d = new Date(ts)
    return `${d.getHours().toString().padStart(2, '0')}:${d.getMinutes().toString().padStart(2, '0')}:${d.getSeconds().toString().padStart(2, '0')}.${d.getMilliseconds().toString().padStart(3, '0')}`
  }
  return (
    <div ref={logRef} className="browser-panel-debug-log" role="log" aria-label="Browser debug log">
      {entries.map((entry: BrowserDebugEntry, idx: number) => (
        <div
          key={`${entry.ts}-${idx}`}
          className={`browser-panel-debug-row is-${entry.level}`}
          title={entry.message}
        >
          <span className="browser-panel-debug-ts">{formatTs(entry.ts)}</span>
          <span className="browser-panel-debug-msg">{entry.message}</span>
        </div>
      ))}
    </div>
  )
}

function BrowserLiveCanvas({
  src,
  zoom = 'fit',
  viewport,
  onClickViewport,
  onWheelViewport,
}: {
  src: string
  zoom?: ZoomOption
  viewport?: BrowserViewportSize
  onClickViewport?: (cssX: number, cssY: number) => void
  onWheelViewport?: (deltaX: number, deltaY: number) => void
}) {
  const stageRef = useRef<HTMLDivElement>(null)
  // Image natural dimensions are device pixels; we render at 1:1 and scale via CSS.
  // The screen→viewport mapping uses the page's actual viewport (window.innerWidth/Height)
  // captured in `viewport` prop, which mirrors the browser engine's viewport size.
  const viewportRef = useRef<HTMLDivElement>(null)

  useStageWheelPassthrough(stageRef, onWheelViewport)

  const handleClick = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      if (!onClickViewport) return
      const stage = stageRef.current
      if (!stage) return
      const rect = stage.getBoundingClientRect()
      const vw = viewport?.width || DEFAULT_BROWSER_VIEWPORT.width
      const vh = viewport?.height || DEFAULT_BROWSER_VIEWPORT.height
      if (rect.width <= 0 || rect.height <= 0) return
      // Map client coords → viewport CSS px (same coordinate system the agent uses).
      const cssX = Math.max(0, Math.min(vw, ((event.clientX - rect.left) / rect.width) * vw))
      const cssY = Math.max(0, Math.min(vh, ((event.clientY - rect.top) / rect.height) * vh))
      onClickViewport(cssX, cssY)
    },
    [onClickViewport, viewport],
  )

  const zoomStyle =
    zoom === 'fit'
      ? undefined
      : ({ ['--browser-panel-zoom' as string]: String(Number(zoom) / 100) } as React.CSSProperties)

  // Browser-native decoding via <img>. Bypass the Canvas 2D middle-man: the
  // browser draws the JPEG straight to the GPU on layout. 3-5x lower paint
  // cost than the previous drawImage path, plus we keep DOM events (click) live.
  return (
    <div
      ref={stageRef}
      className={`browser-panel-stage browser-panel-stage-live browser-panel-stage-fit${
        zoom !== 'fit' ? ' is-zoomed' : ''
      }`}
      style={zoomStyle}
      onClick={onClickViewport ? handleClick : undefined}
      role={onClickViewport ? 'button' : undefined}
      aria-label={onClickViewport ? 'Live browser viewport — click to interact' : undefined}
    >
      <div ref={viewportRef} className="browser-panel-live-img-wrap">
        {src ? <img src={src} alt="" draggable={false} className="browser-panel-live-img" /> : null}
      </div>
    </div>
  )
}

/** 画布滚轮穿透：滚轮滚动 agent 页面（原生非 passive 监听，150ms 节流）。 */
function useStageWheelPassthrough(
  stageRef: RefObject<HTMLDivElement | null>,
  onWheelViewport: ((deltaX: number, deltaY: number) => void) | undefined,
) {
  const lastSentRef = useRef(0)
  useEffect(() => {
    const stage = stageRef.current
    if (!stage || !onWheelViewport) return
    const onWheel = (event: WheelEvent) => {
      event.preventDefault()
      const now = Date.now()
      if (now - lastSentRef.current < 150) return
      lastSentRef.current = now
      onWheelViewport(event.deltaX, event.deltaY)
    }
    stage.addEventListener('wheel', onWheel, { passive: false })
    return () => stage.removeEventListener('wheel', onWheel)
  }, [stageRef, onWheelViewport])
}

function BrowserLiveViewer({
  streamPath,
  isOpen,
  refreshNonce,
  onStatusChange,
  onFrameMeta,
  viewport,
  zoom,
  onClickViewport,
  onWheelViewport,
  onStreamError,
  disabled = false,
}: {
  streamPath: string
  isOpen: boolean
  refreshNonce?: number
  onStatusChange: (status: BrowserStreamStatus) => void
  onFrameMeta?: (meta: import('../../lib/browser-stream-client.js').BrowserStreamFrameMetadata | undefined) => void
  viewport?: BrowserViewportSize
  zoom?: ZoomOption
  onClickViewport?: (cssX: number, cssY: number) => void
  onWheelViewport?: (deltaX: number, deltaY: number) => void
  onStreamError?: (message: string) => void
  /** The embedded WebView2 owns the surface: never open the screencast socket. */
  disabled?: boolean
}) {
  const [frameSrc, setFrameSrc] = useState('')
  const [status, setStatus] = useState<BrowserStreamStatus>('connecting')
  const streamPathRef = useRef(streamPath)
  const hasFrameRef = useRef(false)
  const lastFrameRef = useRef('')
  const [displaySrc, setDisplaySrc] = useState('')

  useEffect(() => {
    if (frameSrc) {
      queueMicrotask(() => setDisplaySrc(frameSrc))
    } else if (lastFrameRef.current) {
      queueMicrotask(() => setDisplaySrc(lastFrameRef.current))
    }
  }, [frameSrc])

  const applyStatus = useCallback(
    (next: BrowserStreamStatus) => {
      setStatus(next)
      onStatusChange(next)
    },
    [onStatusChange],
  )

  useEffect(() => {
    streamPathRef.current = streamPath
  }, [streamPath])

  useEffect(() => {
    // The embedded WebView2 *is* the browser the user is looking at; the agent
    // drives it over CDP. Also opening the screencast socket would spawn a second,
    // private Chromium in the backend and stream frames from a page nobody can see
    // (status=live with frames=0 forever). Exactly one surface per panel.
    if (disabled || !isOpen || !streamPath) {
      hasFrameRef.current = false
      lastFrameRef.current = ''
      // Defer state updates to avoid cascading renders
      requestAnimationFrame(() => {
        setFrameSrc('')
        applyStatus('idle')
      })
      return
    }

    hasFrameRef.current = Boolean(lastFrameRef.current)
    applyStatus(lastFrameRef.current ? 'reconnecting' : 'connecting')

    const disconnect = connectBrowserStream(streamPath, {
      onFrame: (dataUrl, meta) => {
        if (streamPathRef.current !== streamPath) return
        void (async () => {
          if (hasFrameRef.current && (await isMostlyBlankImage(dataUrl))) return
          hasFrameRef.current = true
          lastFrameRef.current = dataUrl
          setFrameSrc(dataUrl)
          setDisplaySrc(dataUrl)
          if (meta) onFrameMeta?.(meta)
          applyStatus('live')
        })()
      },
      onStatus: (next) => {
        if (streamPathRef.current !== streamPath) return
        applyStatus(next)
      },
      onError: (message?: string) => {
        if (streamPathRef.current !== streamPath) return
        if (message) onStreamError?.(message)
        if (!hasFrameRef.current) applyStatus('error')
        else applyStatus('reconnecting')
      },
    })

    return () => {
      disconnect()
    }
  }, [isOpen, streamPath, refreshNonce, applyStatus, disabled])

  if (!displaySrc) {
    return <BrowserEmptyState />
  }

  return (
    <>
      <BrowserLiveCanvas
        src={displaySrc}
        zoom={zoom}
        viewport={viewport}
        onClickViewport={onClickViewport}
        onWheelViewport={onWheelViewport}
      />
    </>
  )
}

export type BrowserPanelProps = {
  isOpen: boolean
  pageUrl?: string
  liveStreamUrl?: string
  streamThreadId?: string
  streamKickNonce?: number
  sharedBrowser?: boolean
  browserMode?: 'evopanel' | 'headed' | 'cdp' | 'headless' | 'embed'
  /** 关闭浏览器这一页（right-stage closeTab），不是收起整栏。 */
  onClose: () => void
  /** 当前右栏标签是否激活。失活时由 browser-embed-surface 隐藏原生窗。 */
  surfaceActive?: boolean
  /** 右栏浏览器页 id。多个页共用一扇原生窗，只有和前台 id 一致时才贴位。 */
  stageId?: string
}

export const BrowserPanel = memo(function BrowserPanel({
  isOpen,
  pageUrl,
  liveStreamUrl,
  streamThreadId,
  streamKickNonce = 0,
  sharedBrowser = false,
  browserMode,
  onClose,
  surfaceActive = true,
  stageId = 'primary',
}: BrowserPanelProps) {
  const runtime = useSyncExternalStore(subscribeBrowserRuntime, getBrowserRuntimeSnapshot)
  // 多标签：标签自己的 pageUrl 是权威；单 HWND 的 runtime.pageUrl 是「当前窗正在看的页」。
  // 新标签 about:blank 时绝不能 live||tab —— 会把上一标签地址串进本标签地址栏。
  // 前台有真实 URL 时，仅在 live 与本标签同趟加载时用 live（导航瞬时对齐）。
  const tabPageUrl = String(pageUrl || '').trim()
  const livePageUrl = String(runtime.pageUrl || '').trim()
  const tabIsBlank = !tabPageUrl || tabPageUrl === 'about:blank'
  const effectivePageUrl = (() => {
    if (!surfaceActive) return tabPageUrl || undefined
    if (tabIsBlank) return undefined
    if (livePageUrl && isSameBrowserLoad(livePageUrl, tabPageUrl)) return livePageUrl
    return tabPageUrl
  })()
  const [zoom, setZoom] = useState<ZoomOption>(() => readStoredEmbedZoom())
  /** WebView 实际比例（Ctrl+滚轮 / 工具栏写入都会更新）。 */
  const [liveZoomPercent, setLiveZoomPercent] = useState<number | null>(null)
  const programmaticFactorRef = useRef<number | null>(null)
  /** 用户已用滚轮改过比例时，适应窗口不再把 ZoomFactor 写回去。 */
  const userZoomLockRef = useRef(false)
  const [streamStatus, setStreamStatus] = useState<BrowserStreamStatus>('idle')
  const [refreshNonce, setRefreshNonce] = useState(0)
  const [refreshBusy, setRefreshBusy] = useState(false)
  // Seeded synchronously: the Tauri marker is already on `window` at first render,
  // so the very first commit already knows whether an embedded WebView2 is the
  // surface. Starting at `false` would let the screencast socket open for one
  // render before the async probe resolves.
  const [embedSupported, setEmbedSupported] = useState(() => browserEmbedSupportedSync())
  const [embedReady, setEmbedReady] = useState(false)
  const [embedFailed, setEmbedFailed] = useState(false)
  // 桌面端有 WebView2 时：缺 streamThreadId（ui.show web-embed）仍走原生嵌入，
  // 避免 iframe 撞 X-Frame-Options（即梦「拒绝连接」现场 2026-12-02）。
  const effectiveThreadId = String(
    streamThreadId ||
      runtime.streamThreadId ||
      (embedSupported ? NATIVE_EMBED_THREAD_ID : '') ||
      '',
  ).trim()
  const effectiveMode = browserMode || runtime.browserMode
  const effectiveShared = sharedBrowser || runtime.sharedBrowser
  const operating = runtime.operating
  // iframe 回退：原生嵌入链路（Tauri invoke）挂起或失败时，面板直接用 iframe
  // 显示网页内容——零后端依赖，保证「打开就有内容」。
  const [iframeFallback, setIframeFallback] = useState(false)
  const [iframeSrc, setIframeSrc] = useState('')
  const [iframeNonce, setIframeNonce] = useState(0)
  const iframeRef = useRef<HTMLIFrameElement | null>(null)
  const [viewport, setViewport] = useState<BrowserViewportSize | undefined>(undefined)
  const [viewportBusy, setViewportBusy] = useState(false)
  const [activePreset, setActivePreset] = useState<BrowserViewportPresetId>('desktop')
  const [isResponsiveMode, setIsResponsiveMode] = useState(false)
  const [debugOpen, setDebugOpen] = useState(false)
  const lastStreamKickRef = useRef(0)

  useEffect(() => {
    let cancelled = false
    // Second confirmation of the synchronous seed: `__TAURI_INTERNALS__` can
    // appear a tick late when the app boots straight into a chat route. Only
    // ever upgrade to `true` here — never downgrade, or a slow probe would
    // re-open the screencast on a surface that already picked the webview.
    void browserEmbedSupported().then((ok) => {
      if (!cancelled && ok) setEmbedSupported(true)
    })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (!isOpen) {
      // Defer state updates to avoid cascading renders
      requestAnimationFrame(() => {
        setEmbedReady(false)
        setEmbedFailed(false)
      })
      return
    }
    dbgLog(
      `[browser-panel] open tid=${effectiveThreadId || '(empty)'} pageUrl=${effectivePageUrl || '(none)'} ` +
        `embedSupported=${embedSupported} transport=${'see /api/browser/transport'}`,
    )
  }, [isOpen, effectiveThreadId, effectivePageUrl, embedSupported])

  const preferEmbeddedBrowser = embedSupported && Boolean(effectiveThreadId)
  // While the embed is mounting there is nothing else worth showing, so the host
  // renders as soon as the path is viable. `embedReady` only gates the *screencast
  // fallback*, never the embed host itself — gating the host on it would deadlock:
  // the flag can only be set by a host that already mounted.
  const useEmbeddedBrowser = preferEmbeddedBrowser && !embedFailed
  const streamPath = useMemo(() => {
    const direct = String(liveStreamUrl || '').trim()
    if (direct) return direct
    const tid = effectiveThreadId
    if (!tid) return ''
    return buildBrowserStreamPath(tid)
  }, [liveStreamUrl, effectiveThreadId])

  const handleRefresh = useCallback(async () => {
    if (iframeFallback || !embedSupported) {
      setIframeNonce((n) => n + 1)
      return
    }
    if (refreshBusy) return
    const tid = effectiveThreadId
    const page = String(effectivePageUrl || '').trim()
    const realPage =
      Boolean(page) &&
      isNavigableBrowserUrl(page) &&
      !page.startsWith('about:') &&
      !/\/browser-embed\/blank(?:\?|#|$)/i.test(page)
    dbgLog(
      `[browser-panel] refresh thread=${tid || '(none)'} embed=${preferEmbeddedBrowser} ` +
        `realPage=${realPage ? page : '(none)'}`,
    )
    setRefreshBusy(true)
    try {
      let reloaded = false
      // Soft-decouple often leaves HWND on boot blank while chrome shows the URL.
      // Reload then "succeeds" on blank and never falls through — navigate first.
      if (realPage && embedSupported) {
        markUserNavigateIntent(page)
        const info = await ensureNativeEmbed({
          url: page,
          stageId,
          reason: 'toolbar-refresh',
          replace: true,
        })
        if (info) {
          reloaded = true
          dbgLog('[browser-panel] refresh via ensureNativeEmbed navigate')
        }
      }
      if (!reloaded && embedSupported) {
        const ok = await browserEmbedReload(
          NATIVE_EMBED_THREAD_ID,
          realPage ? page : null,
        )
        if (ok) {
          reloaded = true
          dbgLog('[browser-panel] refresh via browser_embed_reload')
        }
      }
      if (!reloaded && preferEmbeddedBrowser && tid) {
        // Embed path: reload the live WebView2 page (not the old screencast).
        const result = await sendBrowserCommand(tid, 'reload')
        if (result) {
          reloaded = true
          applyBrowserCommandResponse({
            threadId: result.threadId || tid,
            pageUrl: result.pageUrl,
            pageTitle: result.pageTitle,
            streamWs: result.streamWs,
            canGoBack: result.canGoBack,
            canGoForward: result.canGoForward,
          })
        }
      } else if (!reloaded && streamPath && tid) {
        setStreamStatus((prev) => (prev === 'live' ? 'reconnecting' : prev))
        try {
          await restartBrowserStream(tid)
          reloaded = true
        } catch (err) {
          dbgWarn(`[browser-panel] refresh restart failed ${String(err)}`)
        }
      }
      // Gateway CDP 失败：再试 navigate 同 URL。
      if (!reloaded && tid && realPage) {
        const nav = await sendBrowserCommand(tid, 'navigate', page)
        if (nav) {
          reloaded = true
          applyBrowserCommandResponse({
            threadId: nav.threadId || tid,
            pageUrl: nav.pageUrl || page,
            pageTitle: nav.pageTitle,
            streamWs: nav.streamWs,
            pushHistory: false,
            navigateIntent: true,
          })
        }
      }
      if (!reloaded) {
        dbgWarn('[browser-panel] refresh exhausted — no thread, no url, reload ACL denied?')
      }
      setRefreshNonce((n) => n + 1)
    } finally {
      setRefreshBusy(false)
    }
  }, [
    refreshBusy,
    streamPath,
    effectiveThreadId,
    effectivePageUrl,
    iframeFallback,
    embedSupported,
    preferEmbeddedBrowser,
    stageId,
  ])

  // Frame metadata keeps the click overlay mapped to current viewport CSS px.
  const handleFrameMeta = useCallback(
    (meta: import('../../lib/browser-stream-client.js').BrowserStreamFrameMetadata | undefined) => {
      if (!meta) return
      if (typeof meta.deviceWidth === 'number' && typeof meta.deviceHeight === 'number') {
        setViewport({ width: meta.deviceWidth, height: meta.deviceHeight })
      }
    },
    [],
  )

  const applyViewport = useCallback(
    async (size: BrowserViewportSize, presetId: BrowserViewportPresetId) => {
      if (viewportBusy) return
      const tid = effectiveThreadId
      dbgLog(
        `[browser-panel] applyViewport thread=${tid || '(none)'} preset=${presetId} ${size.width}x${size.height}`,
      )
      setViewportBusy(true)
      setActivePreset(presetId)
      try {
        if (!tid) {
          setViewport(size)
          return
        }
        const ok = await setBrowserViewport(tid, size)
        dbgLog(`[browser-panel] applyViewport ok=${ok}`)
        if (ok) setViewport(size)
      } finally {
        setViewportBusy(false)
      }
    },
    [effectiveThreadId, viewportBusy],
  )

  // 画布滚轮穿透：把滚轮增量转发给 agent 页面（引擎 scroll），150ms 节流
  const wheelThrottleRef = useRef(0)
  const handleWheelViewport = useCallback(
    (deltaX: number, deltaY: number) => {
      const tid = effectiveThreadId
      if (!tid) return
      const now = Date.now()
      if (now - wheelThrottleRef.current < 150) return
      wheelThrottleRef.current = now
      void scrollBrowserBy(tid, deltaX, deltaY)
    },
    [effectiveThreadId],
  )

  const [navBusy, setNavBusy] = useState(false)
  const [navError, setNavError] = useState('')
  const localPathToFileUrl = useCallback((rawPath: string) => {
    const text = String(rawPath || '').trim()
    if (!text) return ''
    if (/^(file:|https?:|about:|data:)/i.test(text)) return text
    const norm = text.replace(/\\/g, '/')
    if (norm.startsWith('//')) return `file:${norm}`
    if (/^[a-zA-Z]:\//.test(norm)) return `file:///${norm}`
    return `file:///${norm.replace(/^\//, '')}`
  }, [])
  const handleNavigate = useCallback(
    async (url: string) => {
      const raw = String(url || '').trim()
      const normalized =
        /^(https?:|about:|file:|data:)/i.test(raw)
          ? raw
          : /^[a-zA-Z]:[\\/]/.test(raw) || raw.startsWith('\\\\')
            ? localPathToFileUrl(raw)
            : 'https://' + raw
      const tid = String(effectiveThreadId || '').trim()
      // iframe 路径：显式回退 / 无嵌入能力 / 尚无引擎 thread —— 地址栏直接驱动 iframe
      if (iframeFallback || !embedSupported || !tid) {
        setIframeFallback(true)
        setIframeSrc(normalized)
        applyBrowserCommandResponse({
          threadId: tid,
          pageUrl: normalized,
          pageTitle: '',
          streamWs: '',
          pushHistory: true,
          navigateIntent: true,
        })
        return
      }
      if (navBusy) return
      setNavBusy(true)
      setNavError('')
      try {
        // 先压逻辑栈 + 解 park/贴 HWND（空白新标签），再补 CDP 对齐引擎态。
        // stageId 钉死本签：settle 时用户若已切走，禁止把 URL 写进另一签。
        applyBrowserCommandResponse({
          threadId: tid,
          pageUrl: normalized,
          pageTitle: '',
          streamWs: '',
          pushHistory: true,
          navigateIntent: true,
          stageId,
        })
        const result = await sendBrowserCommand(tid, 'navigate', normalized)
        if (result) {
          const settled = sanitizeBrowserPageUrl(result.pageUrl, normalized) || normalized
          if (isBrowserInternalErrorUrl(result.pageUrl)) {
            setNavError('页面加载失败，请检查网址或网络后重试')
          } else if (settled !== normalized) {
            // 重定向：用最终 URL 更新栈顶（再 push 一次会去重同 URL）。
            pushBrowserTabHistory(settled, result.pageTitle || '', stageId)
            void ensureNativeEmbed({
              url: settled,
              stageId,
              reason: 'address-bar-redirect',
              replace: true,
            })
          }
          applyBrowserCommandResponse({
            threadId: result.threadId || tid,
            pageUrl: settled,
            pageTitle: result.pageTitle,
            streamWs: result.streamWs,
            stageId,
          })
        } else {
          // CDP 失败时 upsert 已在 applyBrowserCommandResponse 里发起；再补一枪贴位。
          dbgWarn(`[browser-panel] CDP navigate failed; HWND upsert already seeded url=${normalized}`)
          void ensureNativeEmbed({
            url: normalized,
            stageId,
            reason: 'address-bar-cdp-miss',
            replace: true,
          })
        }
        setRefreshNonce((n) => n + 1)
      } finally {
        setNavBusy(false)
      }
    },
    [effectiveThreadId, navBusy, iframeFallback, embedSupported, stageId, localPathToFileUrl],
  )
  const handleBack = useCallback(async () => {
    if (iframeFallback || !embedSupported) {
      iframeRef.current?.contentWindow?.history.back()
      return
    }
    if (navBusy) return
    const target = stepBrowserTabHistory(-1)
    if (!target) {
      setNavError('没有上一页')
      return
    }
    setNavBusy(true)
    setNavError('')
    try {
      markUserNavigateIntent(target)
      // 单 HWND：用 replace 跳到逻辑栈目标，不碰 window.history.back()。
      await ensureNativeEmbed({
        url: target,
        stageId,
        reason: 'history-back',
        replace: true,
      })
      setRefreshNonce((n) => n + 1)
    } finally {
      setNavBusy(false)
    }
  }, [navBusy, iframeFallback, embedSupported, stageId])
  const handleForward = useCallback(async () => {
    if (iframeFallback || !embedSupported) {
      iframeRef.current?.contentWindow?.history.forward()
      return
    }
    if (navBusy) return
    const target = stepBrowserTabHistory(1)
    if (!target) {
      setNavError('没有下一页')
      return
    }
    setNavBusy(true)
    setNavError('')
    try {
      markUserNavigateIntent(target)
      await ensureNativeEmbed({
        url: target,
        stageId,
        reason: 'history-forward',
        replace: true,
      })
      setRefreshNonce((n) => n + 1)
    } finally {
      setNavBusy(false)
    }
  }, [navBusy, iframeFallback, embedSupported, stageId])

  const pathToFileUrl = useCallback((absPath: string) => {
    const norm = String(absPath || '')
      .trim()
      .replace(/\\/g, '/')
    if (!norm) return ''
    if (norm.startsWith('file:')) return norm
    if (norm.startsWith('//')) return `file:${norm}`
    return `file:///${norm}`
  }, [])

  const handleOpenLocalFile = useCallback(async () => {
    try {
      const dlg = await import('@tauri-apps/plugin-dialog')
      const picked = await dlg.open({
        multiple: false,
        title: '打开本地文件',
        filters: [
          { name: '网页 / 文档', extensions: ['html', 'htm', 'pdf', 'txt', 'md', 'svg', 'png', 'jpg', 'jpeg', 'webp'] },
          { name: '所有文件', extensions: ['*'] },
        ],
      })
      const path = typeof picked === 'string' ? picked : ''
      if (!path) return
      await handleNavigate(pathToFileUrl(path))
    } catch (err) {
      setNavError(String((err as Error)?.message || err || '无法打开文件选择器'))
    }
  }, [handleNavigate, pathToFileUrl])

  const handleOpenLocalFolder = useCallback(async () => {
    try {
      const dlg = await import('@tauri-apps/plugin-dialog')
      const picked = await dlg.open({
        directory: true,
        multiple: false,
        title: '打开本地 / 映射盘 / 网络目录',
      })
      const path = typeof picked === 'string' ? picked : ''
      if (!path) return
      // Prefer index.html inside the folder when present; otherwise open folder via file://
      const indexCandidate = path.replace(/[/\\]+$/, '') + '\\index.html'
      let target = pathToFileUrl(path)
      try {
        const { invoke } = await import('@tauri-apps/api/core')
        const st = await invoke<{ isFile?: boolean } | null>('preview_stat_file', {
          path: indexCandidate,
        }).catch(() => null)
        if (st && (st as { is_file?: boolean; isFile?: boolean }).is_file !== false) {
          // preview_stat_file shape varies; if call succeeded and path looks like file, use index.
          if ((st as { is_file?: boolean }).is_file === true || (st as { isFile?: boolean }).isFile === true) {
            target = pathToFileUrl(indexCandidate)
          }
        }
      } catch {
        /* optional probe */
      }
      await handleNavigate(target)
    } catch (err) {
      setNavError(String((err as Error)?.message || err || '无法打开目录选择器'))
    }
  }, [handleNavigate, pathToFileUrl])

  // 引擎标签页轮询：只读会话里记下的地址，不跑页面脚本。3s 节流。
  //
  // A failing tabList is NOT exceptional — the embed CDP path can be
  // unavailable for stretches (before the WebView registers, after it is torn
  // down). It must not be loud: a fixed 3s interval against a broken endpoint
  // produces an endless 500 stream that buries real signals, and the panel
  // silently keeps a stale tab list. Back off to 15s while failing, restore 3s
  // once it recovers, and log each state transition exactly once instead of
  // once per tick.
  useEffect(() => {
    const tid = effectiveThreadId
    // 仅前台签轮询：FORCE_MOUNT 下后台实例一起 setBrowserTabs 会把 HWND 残留 URL 写串。
    if (!isOpen || !tid || !surfaceActive) {
      return
    }
    let cancelled = false
    let timer = 0
    let failStreak = 0
    let loggedDown = false
    const PULL_OK_MS = 3000
    const PULL_DOWN_MS = 15000
    const pull = async () => {
      if (cancelled) return
      const res = await listBrowserTabs(tid)
      if (cancelled) return
      if (res?.ok) {
        setBrowserTabs(res.tabs)
        if (loggedDown) {
          dbgLog('[browser-panel] tabList recovered')
          loggedDown = false
        }
        failStreak = 0
        schedule(PULL_OK_MS)
        return
      }
      // Keep the last good list so the tabstrip does not flicker to empty on
      // a transient failure; only a confirmed empty result clears it.
      failStreak += 1
      if (!loggedDown) {
        dbgWarn(
          `[browser-panel] tabList failing tid=${tid} — backing off to ${PULL_DOWN_MS / 1000}s ` +
            '(backend 500; see "browser_tabs_list FAILED" in the gateway log for the cause)',
        )
        loggedDown = true
      }
      schedule(Math.min(PULL_DOWN_MS, PULL_OK_MS * Math.min(failStreak, 5)))
    }
    const schedule = (ms: number) => {
      timer = window.setTimeout(() => void pull(), ms)
    }
    void pull()
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [isOpen, effectiveThreadId, refreshNonce, surfaceActive])

  const [streamError, setStreamError] = useState('')
  const handleStreamError = useCallback((message: string) => {
    setStreamError(String(message || '').trim())
  }, [])

  // Stable identities for BrowserEmbedHost. Inline arrows here would be new
  // references on every parent render, and since `mount()` is keyed on
  // onReady/onFailed, each re-render would cancel the in-flight mount (via the
  // effect cleanup) and start a fresh one. `mount()` awaits ~2.4s of rAF frames
  // for layout, so it would be cancelled before it ever reached the upsert call
  // and the embed would never become ready.
  const handleEmbedReady = useCallback(() => setEmbedReady(true), [])
  const handleEmbedFailed = useCallback(() => setEmbedFailed(true), [])

  const handleViewportClick = useCallback(
    async (cssX: number, cssY: number) => {
      const tid = effectiveThreadId
      if (!tid) return
      dbgLog(
        `[browser-panel] click thread=${tid} viewport=(${viewport?.width},${viewport?.height}) click=(${cssX.toFixed(0)},${cssY.toFixed(0)})`,
      )
      // Fire-and-forget: live frames update naturally via CDP screencast.
      void clickBrowserAt(tid, { x: cssX, y: cssY })
    },
    [effectiveThreadId, viewport],
  )

  // Screenshot completed — reconnect WS only (no restart API; backend already restored stream).
  useEffect(() => {
    if (!isOpen || !streamKickNonce || streamKickNonce === lastStreamKickRef.current) return
    lastStreamKickRef.current = streamKickNonce
    setStreamStatus((prev) => (prev === 'live' ? 'reconnecting' : prev))
    setRefreshNonce((n) => n + 1)
  }, [streamKickNonce, isOpen])

  // The screencast fallback must stay out of the way the entire time the
  // embedded webview is the intended surface — not merely while it boots.
  //
  // `embedReady` flips as soon as the CDP endpoint registers, which happens
  // while the page is still blank. Gating only on "not ready yet" (the old
  // `!embedReady && !embedFailed`) made `hasStream` revive the moment the
  // channel came up, so BrowserLiveViewer seized the stage and the embed host
  // never mounted. `streamPath` is non-empty in embed mode too (the backend
  // always advertises stream_ws), which is what triggered it.
  //
  // The surface is chosen by intent, not by readiness: as soon as the embed
  // path is viable and has not failed, it owns the stage. The WS is closed
  // there, so the two surfaces can never both draw.
  const embedPending = preferEmbeddedBrowser && !embedFailed
  const hasStream = Boolean(streamPath) && !embedPending
  const embedThreadId = effectiveThreadId
  // Surface-selection diagnostic. The three surfaces are mutually exclusive and
  // picking the wrong one fails silently (blank stage, no error anywhere), so
  // log the decision inputs whenever they change rather than after the fact.
  useEffect(() => {
    dbgLog(
      `[browser-panel] surface embedSupported=${embedSupported} threadId=${effectiveThreadId || '(empty)'} ` +
        `preferEmbed=${preferEmbeddedBrowser} embedReady=${embedReady} embedFailed=${embedFailed} ` +
        `hasStream=${hasStream} mode=${effectiveMode || '(none)'}`,
    )
  }, [embedSupported, effectiveThreadId, preferEmbeddedBrowser, embedReady, embedFailed, hasStream, effectiveMode])


  // 'evopanel' = in-process Playwright engine. Browser lives in EvoPanel — there
  // is no separate desktop Chrome window to switch to, so suppress the "Chrome
  // opened on your desktop" hint. Only legacy `headed` / external `cdp` paths
  // keep that copy.
  const isExternalShared = effectiveMode === 'headed' || effectiveMode === 'cdp'
  const showSharedBrowserHint =
    !useEmbeddedBrowser &&
    !preferEmbeddedBrowser &&
    effectiveMode !== 'embed' &&
    effectiveMode !== 'evopanel' &&
    (effectiveShared || isExternalShared)
  const sharedBrowserHint =
    effectiveMode === 'cdp'
      ? '已连接你本机的 Chrome，请直接在那个窗口操作（与 Agent 共用同一浏览器）。'
      : 'Chrome 已在桌面打开，请直接在那个窗口操作（与 Agent 共用同一浏览器）。'
  const showStreamPreviewLabel = showSharedBrowserHint && hasStream
  const zoomVisible = preferEmbeddedBrowser || (hasStream && !useEmbeddedBrowser)

  const panelRootRef = useRef<HTMLDivElement | null>(null)

  const handleZoomChange = useCallback((next: ZoomOption) => {
    userZoomLockRef.current = false
    setZoom(next)
    try {
      localStorage.setItem(EMBED_ZOOM_STORAGE_KEY, next)
    } catch {
      /* ignore */
    }
  }, [])

  useEffect(() => {
    if (!preferEmbeddedBrowser) return
    let cancelled = false
    let unlisten: (() => void) | undefined
    void import('@tauri-apps/api/event').then(async ({ listen }) => {
      if (cancelled) return
      unlisten = await listen<{ factor?: number }>('browser-embed-zoom', (ev) => {
        const factor = Number(ev.payload?.factor)
        if (!Number.isFinite(factor) || factor <= 0) return
        const percent = Math.round(factor * 100)
        setLiveZoomPercent(percent)
        const programmed = programmaticFactorRef.current
        if (programmed != null && Math.abs(factor - programmed) > 0.035) {
          userZoomLockRef.current = true
        }
      })
    })
    return () => {
      cancelled = true
      unlisten?.()
    }
  }, [preferEmbeddedBrowser])

  // 把工具栏缩放落到 WebView2 ZoomFactor（CSS zoom 管不到原生 HWND）。
  // 「适应窗口」跟槽位尺寸走：侧栏窄 → 更小；窗口放大 → 更大。
  // 冷启动：embedReady 早于 HWND 可探测 → 等 probe 有非零客户区再 setZoom，避免 false。
  useEffect(() => {
    if (!preferEmbeddedBrowser || !embedReady || !surfaceActive) return
    const tid = String(embedThreadId || effectiveThreadId || '').trim()
    if (!tid) return
    let cancelled = false
    let timer = 0
    const waitHwndUntil = Date.now() + 4000

    const apply = async (opts?: { allowHwndWait?: boolean }) => {
      if (cancelled || userZoomLockRef.current) return
      const allowHwndWait = opts?.allowHwndWait !== false
      const probe = await browserEmbedProbeCoords(NATIVE_EMBED_THREAD_ID)
      if (cancelled) return
      const wc = probe?.webviewClient
      if (!wc || !(wc.w > 8 && wc.h > 8)) {
        // HWND 尚未可读：短延迟后再试，不刷 warn；超过截止则放弃本次。
        if (allowHwndWait && Date.now() < waitHwndUntil) {
          timer = window.setTimeout(() => {
            void apply({ allowHwndWait: true })
          }, 200)
        }
        return
      }
      const slot =
        panelRootRef.current?.querySelector('.browser-panel-embed-slot') ||
        panelRootRef.current?.querySelector('.browser-panel-body')
      const rect = slot instanceof HTMLElement ? slot.getBoundingClientRect() : null
      const factor = embedZoomFactor(zoom, rect?.width || 0, rect?.height || 0)
      programmaticFactorRef.current = factor
      const ok = await browserEmbedSetZoom(tid, factor)
      if (!ok && !cancelled) {
        dbgWarn(`[browser-panel] setZoom failed factor=${factor} zoom=${zoom}`)
      }
    }

    void apply({ allowHwndWait: true })
    if (zoom !== 'fit') {
      return () => {
        cancelled = true
        window.clearTimeout(timer)
      }
    }

    const schedule = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        void apply({ allowHwndWait: false })
      }, 120)
    }
    window.addEventListener('resize', schedule)
    window.addEventListener('evopanel:xm-dock-layout', schedule)
    window.addEventListener('ui-zoom-change', schedule)
    const ro =
      typeof ResizeObserver !== 'undefined' && panelRootRef.current
        ? new ResizeObserver(schedule)
        : null
    if (panelRootRef.current) ro?.observe(panelRootRef.current)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
      window.removeEventListener('resize', schedule)
      window.removeEventListener('evopanel:xm-dock-layout', schedule)
      window.removeEventListener('ui-zoom-change', schedule)
      ro?.disconnect()
    }
  }, [preferEmbeddedBrowser, embedReady, surfaceActive, embedThreadId, effectiveThreadId, zoom])

  // 内嵌 WebView2 可用时不要再铺一层 iframe。iframe 只显示打开时的地址
  // （例如百度首页），CDP 仍驱动槽外的原生窗口去搜索，两扇窗各看各的。
  useEffect(() => {
    if (preferEmbeddedBrowser && iframeFallback) setIframeFallback(false)
  }, [preferEmbeddedBrowser, iframeFallback])

  return (
    <div
      ref={panelRootRef}
      className={`react-chat-collab-exec-panel react-chat-browser-panel react-chat-browser-panel-content is-browser-surface${
        operating ? ' is-agent-operating' : ''
      }`}
      role="region"
      aria-label="Browser"
    >
      <BrowserChromeBar
        pageUrl={effectivePageUrl || iframeSrc || undefined}
        refreshBusy={refreshBusy}
        canRefresh={
          preferEmbeddedBrowser ||
          hasStream ||
          iframeFallback ||
          Boolean(iframeSrc || effectivePageUrl)
        }
        zoom={zoom}
        liveZoomPercent={preferEmbeddedBrowser ? liveZoomPercent : null}
        zoomVisible={zoomVisible || isResponsiveMode}
        viewportBusy={viewportBusy}
        viewport={viewport || DEFAULT_BROWSER_VIEWPORT}
        onViewportSizeChange={(size) => void applyViewport(size, 'custom')}
        onNavigate={(url) => void handleNavigate(url)}
        onBack={
          iframeFallback || hasStream || preferEmbeddedBrowser || Boolean(effectiveThreadId)
            ? () => void handleBack()
            : undefined
        }
        onForward={
          iframeFallback || hasStream || preferEmbeddedBrowser || Boolean(effectiveThreadId)
            ? () => void handleForward()
            : undefined
        }
        canGoBack={runtime.canGoBack === true}
        canGoForward={runtime.canGoForward === true}
        navBusy={navBusy}
        onZoomChange={handleZoomChange}
        onRefresh={() => void handleRefresh()}
        isResponsiveMode={isResponsiveMode}
        onToggleResponsiveMode={() => setIsResponsiveMode((v) => !v)}
        onClose={onClose}
        debugOpen={debugOpen}
        onToggleDebug={() => {
          setDebugOpen((prev) => {
            const next = !prev
            if (next) dbgLog('[browser-panel] debug log opened')
            return next
          })
        }}
      />
      {navError ? (
        <div className="browser-panel-nav-error" role="alert">
          <span className="browser-panel-nav-error-text">{navError}</span>
          <button
            type="button"
            className="browser-panel-tb-btn"
            onClick={() => setNavError('')}
            title="关闭提示"
            aria-label="关闭提示"
          >
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden>
              <path d="M18 6 6 18" />
              <path d="m6 6 12 12" />
            </svg>
          </button>
        </div>
      ) : null}
      <div className="react-chat-collab-exec-panel-body browser-panel-body browser-panel-body-live">
        {showSharedBrowserHint ? (
          <div className="browser-panel-shared-hint" role="status">
            <BrowserPanelIcon className="browser-panel-shared-hint-icon" />
            <p className="browser-panel-shared-hint-text">{sharedBrowserHint}</p>
          </div>
        ) : null}
        {!(iframeSrc || effectivePageUrl) ? (
          <BrowserEmptyState
            onOpenLocalFile={() => void handleOpenLocalFile()}
            onOpenLocalFolder={() => void handleOpenLocalFolder()}
          />
        ) : preferEmbeddedBrowser && embedThreadId && !embedFailed ? (
          <BrowserEmbedHost
            isOpen={isOpen}
            surfaceActive={surfaceActive}
            stageId={stageId}
            threadId={embedThreadId}
            pageUrl={effectivePageUrl}
            onReady={handleEmbedReady}
            onFailed={handleEmbedFailed}
          />
        ) : !preferEmbeddedBrowser &&
          (iframeFallback || !embedSupported || (!effectiveThreadId && !hasStream)) ? (
            <div className="browser-panel-iframe-host">
              <iframe
                key={`iframe-${iframeNonce}-${iframeSrc || effectivePageUrl}`}
                ref={iframeRef}
                src={iframeSrc || effectivePageUrl}
                className="browser-panel-iframe"
                title="内置浏览器"
                sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads"
                referrerPolicy="no-referrer-when-downgrade"
              />
            </div>
        ) : hasStream ? (
          <div className={`browser-panel-live-host${showStreamPreviewLabel ? ' is-preview' : ''}`}>
            {showStreamPreviewLabel ? <div className="browser-panel-preview-label">侧栏预览</div> : null}
            {operating ? (
              <div className="browser-panel-op-float" role="status">
                <span className="browser-panel-op-dot" aria-hidden="true"></span>
                Agent 正在操作浏览器…
              </div>
            ) : null}
            {streamError && streamStatus !== 'live' ? (
              <div className="browser-panel-stream-notice is-error" role="alert">
                <p className="browser-panel-stream-notice-msg">{streamError}</p>
                <button type="button" className="browser-panel-viewport-btn" onClick={() => { setStreamError(''); void handleRefresh() }}>
                  重试
                </button>
              </div>
            ) : streamStatus === 'live' && !runtime.lastFrameMeta ? (
              <div className="browser-panel-stream-notice is-stale" role="status">
                <p className="browser-panel-stream-notice-msg">
                  已连接视频流，但引擎还没有送出画面。
                </p>
                <p className="browser-panel-stream-notice-hint">
                  thread=<code>{effectiveThreadId || '(空)'}</code> · status=live · frames=0
                </p>
                <button
                  type="button"
                  className="browser-panel-viewport-btn"
                  onClick={() => { setStreamError(''); void handleRefresh() }}
                >
                  重连
                </button>
              </div>
            ) : null}
            <BrowserLiveViewer
              streamPath={streamPath}
              isOpen={isOpen}
              refreshNonce={refreshNonce}
              onStatusChange={setStreamStatus}
              onFrameMeta={handleFrameMeta}
              viewport={viewport}
              zoom={zoom}
              onClickViewport={effectiveThreadId ? handleViewportClick : undefined}
              onWheelViewport={effectiveThreadId ? handleWheelViewport : undefined}
              onStreamError={handleStreamError}
              disabled={preferEmbeddedBrowser}
            />
          </div>
        ) : (
          <BrowserEmptyState
            onOpenLocalFile={() => void handleOpenLocalFile()}
            onOpenLocalFolder={() => void handleOpenLocalFolder()}
          />
        )}
        {debugOpen ? (
          <div className="browser-panel-debug-pane" aria-label="Browser debug log panel">
            <div className="browser-panel-debug-toolbar">
              <span className="browser-panel-debug-title">Debug</span>
              <button
                type="button"
                className="browser-panel-debug-clear"
                onClick={() => clearBrowserDebug()}
                title="Clear log"
              >
                清空
              </button>
            </div>
            <BrowserDebugLog />
          </div>
        ) : null}
      </div>
    </div>
  )
})

/** ════════════════════════════════════════════════════════════
 *  Toolbar toggle icon — globe / network
 * ════════════════════════════════════════════════════════════ */
export function BrowserToolbarIcon() {
  return <GlobeNetworkIcon />
}
