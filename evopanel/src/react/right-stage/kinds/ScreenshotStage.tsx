/**
 * 右侧「截图」预览：CUA / 电脑控制 / 浏览器工具产物。
 * data.uri 可为 browser-snapshots API、serve-file、http(s)、data URL、本机绝对路径。
 *
 * 本机 Temp 二维码：异步拼 Gateway serve-file（带真实端口）；失败再 convertFileSrc /
 * Tauri preview_read_file_range → blob，避免相对 /api 吃到 SPA 壳。
 */
import { useEffect, useRef, useState } from 'react'
import { resolveBrowserScreenshotSrcAsync } from '../../../lib/chat-normalize.js'
import {
  isEphemeralHostImagePath,
  normalizeLocalImagePath,
  resolveChatImageSrc,
  resolveLocalImageServeFileSrcAsync,
  stripFileUrlToHostPath,
} from '../../../lib/chat-image-src.js'
import type { RightStageKindRenderProps } from '../../../lib/right-stage/right-stage-registry.js'

type ShotData = {
  uri?: string
  mimeType?: string
  title?: string
}

/** Host FS path (after stripping file://). */
function toHostFsPath(uri: string): string {
  return normalizeLocalImagePath(stripFileUrlToHostPath(uri))
}

function looksLikeLocalAbsPath(uri: string): boolean {
  const u = toHostFsPath(uri)
  if (!u || /^https?:\/\//i.test(u) || u.startsWith('data:') || u.startsWith('blob:')) return false
  return (
    /^[a-zA-Z]:[\\/]/.test(u) ||
    (u.startsWith('/') && !u.startsWith('/api/') && !u.startsWith('/mnt/'))
  )
}

function guessMime(path: string): string {
  const lower = String(path || '').toLowerCase()
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg'
  if (lower.endsWith('.gif')) return 'image/gif'
  if (lower.endsWith('.webp')) return 'image/webp'
  return 'image/png'
}

async function tryConvertFileSrc(absPath: string): Promise<string> {
  try {
    const { convertFileSrc } = await import('@tauri-apps/api/core')
    const url = convertFileSrc(absPath)
    return typeof url === 'string' && url ? url : ''
  } catch {
    return ''
  }
}

function base64ToUint8Array(b64: string): Uint8Array {
  const bin = atob(b64)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}

/** 桌面端：preview_read_file_range → blob:（不依赖 Gateway / asset）。 */
async function tryTauriBlobUrl(absPath: string): Promise<string> {
  try {
    const { invoke } = await import('@tauri-apps/api/core')
    const max = 8 * 1024 * 1024
    const resp = await invoke<{ total: number; data_base64: string }>('preview_read_file_range', {
      path: absPath,
      offset: 0,
      length: max,
    })
    if (!resp || typeof resp.data_base64 !== 'string' || !resp.data_base64) return ''
    const bytes = base64ToUint8Array(resp.data_base64)
    if (!bytes.byteLength) return ''
    const blob = new Blob([bytes], { type: guessMime(absPath) })
    return URL.createObjectURL(blob)
  } catch {
    return ''
  }
}

async function resolveLocalShotSrc(hostPath: string): Promise<string> {
  // Temp 二维码：本机读盘最稳（不依赖 Gateway 端口缓存 / asset 协议）
  if (isEphemeralHostImagePath(hostPath)) {
    const blob = await tryTauriBlobUrl(hostPath)
    if (blob) return blob
  }
  // Gateway serve-file（异步等到真实端口）
  const serve = await resolveLocalImageServeFileSrcAsync(hostPath)
  if (serve && !serve.includes('://127.0.0.1:0/')) return serve
  // Tauri asset
  const asset = await tryConvertFileSrc(hostPath)
  if (asset) return asset
  // 非 Temp 本机路径再试 blob
  const blob = await tryTauriBlobUrl(hostPath)
  if (blob) return blob
  return serve || ''
}

export function ScreenshotStage({ surface }: RightStageKindRenderProps) {
  const data = (surface.data || {}) as ShotData
  const uri = String(data.uri || '').trim()
  const hostPath = toHostFsPath(uri)
  const title = String(data.title || surface.title || '截图').trim() || '截图'
  const [src, setSrc] = useState('')
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(Boolean(uri))
  const blobUrlRef = useRef<string | null>(null)
  const triedFallback = useRef(false)

  useEffect(() => {
    let cancelled = false
    setErr('')
    setLoading(Boolean(uri))
    triedFallback.current = false
    if (blobUrlRef.current) {
      try {
        URL.revokeObjectURL(blobUrlRef.current)
      } catch {
        /* ignore */
      }
      blobUrlRef.current = null
    }
    if (!uri) {
      setSrc('')
      setLoading(false)
      return
    }

    void (async () => {
      try {
        if (isEphemeralHostImagePath(hostPath) || looksLikeLocalAbsPath(uri)) {
          const local = await resolveLocalShotSrc(hostPath)
          if (cancelled) return
          if (local.startsWith('blob:')) blobUrlRef.current = local
          if (local) {
            setSrc(local)
            setLoading(false)
            return
          }
        }

        const sync = resolveChatImageSrc(uri)
        if (sync) {
          if (cancelled) return
          setSrc(sync)
          setLoading(false)
          return
        }

        const asyncShot = await resolveBrowserScreenshotSrcAsync(uri)
        if (cancelled) return
        if (asyncShot) {
          setSrc(asyncShot)
          setLoading(false)
          return
        }

        // 勿把 file:// 直接塞给 <img>（WebView 会拦）
        setSrc(looksLikeLocalAbsPath(uri) ? '' : uri)
        setLoading(false)
        if (looksLikeLocalAbsPath(uri)) {
          const name = hostPath.split(/[/\\]/).pop() || hostPath
          setErr(`截图加载失败（文件可能已过期或被清理）：${name}`)
        }
      } catch {
        if (!cancelled) {
          setLoading(false)
          setErr('截图加载失败')
        }
      }
    })()

    return () => {
      cancelled = true
      if (blobUrlRef.current) {
        try {
          URL.revokeObjectURL(blobUrlRef.current)
        } catch {
          /* ignore */
        }
        blobUrlRef.current = null
      }
    }
  }, [uri, hostPath])

  const onImgError = () => {
    if (triedFallback.current || !looksLikeLocalAbsPath(uri)) {
      const name = hostPath.split(/[/\\]/).pop() || uri
      setErr(
        looksLikeLocalAbsPath(uri)
          ? `截图加载失败（文件可能已过期或被清理）：${name}`
          : '截图加载失败',
      )
      return
    }
    triedFallback.current = true
    void (async () => {
      // img 失败：再试 convertFileSrc + 本机 blob（已剥 file://）
      const asset = await tryConvertFileSrc(hostPath)
      if (asset && asset !== src) {
        setErr('')
        setSrc(asset)
        return
      }
      const blob = await tryTauriBlobUrl(hostPath)
      if (blob) {
        if (blobUrlRef.current) {
          try {
            URL.revokeObjectURL(blobUrlRef.current)
          } catch {
            /* ignore */
          }
        }
        blobUrlRef.current = blob
        setErr('')
        setSrc(blob)
        return
      }
      const name = hostPath.split(/[/\\]/).pop() || hostPath
      setErr(`截图加载失败（文件可能已过期或被清理）：${name}`)
    })()
  }

  return (
    <aside
      className="react-chat-right-stage-panel react-chat-screenshot-panel"
      role="region"
      aria-label={title}
    >
      <div className="xw-right-shot">
        {!uri ? (
          <div className="xw-right-shot__empty" role="status">
            暂无截图
          </div>
        ) : err ? (
          <div className="xw-right-shot__err" role="alert">
            <p>{err}</p>
            <p className="xw-right-shot__err-hint">请让助手重新生成二维码后再打开侧栏。</p>
          </div>
        ) : loading && !src ? (
          <div className="xw-right-shot__empty" role="status">
            加载中…
          </div>
        ) : (
          <div className="xw-right-shot__frame">
            <img
              className="xw-right-shot__img"
              src={src || uri}
              alt={title}
              onError={onImgError}
            />
          </div>
        )}
      </div>
    </aside>
  )
}
