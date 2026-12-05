/**
 * 主线程长任务观测（loop-lag 护栏前端侧，对应 docs/design/v4-snapshot-slimming-and-loop-guards.md 4.3）。
 *
 * PerformanceObserver 采 longtask：>200ms 的主线程任务计数 + 采样入环形缓冲，
 * 节流 console.warn，并落盘 frontend-*.log（卡死时 console 常来不及看）。
 *
 * 开销：仅 observer 回调 + 数组 push，无 rAF 无轮询；报告节流 10s。
 * 诊断口：window.__dumpEvoflowLongtasks() 返回环形缓冲（最近 100 条）。
 *
 * 启动期一次性副作用，不放 init() 包装（同 3-recovery.js 约定）。
 */

const TASK_THRESHOLD_MS = 200
/** 单条 ≥1s 立即落盘，不等 10s 节流——对应「点发送后彻底卡死」对账。 */
const URGENT_MS = 1_000
const REPORT_INTERVAL_MS = 10_000
const RING_MAX = 100

const ring = []
let pendingCount = 0
let pendingMaxMs = 0
let lastReportAt = 0

function persistFrontendLog(level, message) {
  try {
    if (typeof window === 'undefined') return
    const w = window
    if (!(w.__TAURI__?.core?.invoke || w.__TAURI_INTERNALS__)) return
    void import('@tauri-apps/api/core')
      .then((m) => m.invoke('append_frontend_log', { level, message: String(message).slice(0, 11_500) }))
      .catch(() => {})
  } catch {
    /* best-effort */
  }
}

const report = (now) => {
  if (pendingCount === 0) return
  const summary = `[longtask] ${pendingCount} 个 >${TASK_THRESHOLD_MS}ms 主线程任务，最长 ${pendingMaxMs.toFixed(0)}ms`
  console.warn(summary)
  persistFrontendLog(pendingMaxMs >= URGENT_MS ? 'error' : 'warn', summary)
  pendingCount = 0
  pendingMaxMs = 0
  lastReportAt = now
}

try {
  if (typeof PerformanceObserver !== 'undefined') {
    const obs = new PerformanceObserver((list) => {
      const now = performance.now()
      for (const entry of list.getEntries()) {
        if (entry.duration < TASK_THRESHOLD_MS) continue
        pendingCount += 1
        if (entry.duration > pendingMaxMs) pendingMaxMs = entry.duration
        const sample = {
          at: Date.now(),
          durationMs: Math.round(entry.duration),
          name: entry.name,
          containerType: entry.containerType || undefined,
          containerName: entry.containerName || undefined,
          containerId: entry.containerId || undefined,
        }
        ring.push(sample)
        if (ring.length > RING_MAX) ring.shift()
        if (entry.duration >= URGENT_MS) {
          const line = `[longtask] urgent ${sample.durationMs}ms name=${sample.name || '?'} at=${new Date(sample.at).toISOString()}`
          console.error(line, sample)
          persistFrontendLog('error', `${line} ${JSON.stringify(sample)}`)
        }
      }
      if (now - lastReportAt >= REPORT_INTERVAL_MS) report(now)
    })
    obs.observe({ type: 'longtask', buffered: true })

    // 【self-evolution-bot · 2026-12-05 · 第144轮 · 模型:Xing4.1-Preview】
    // 改了什么：新增 long-animation-frame 归因观测器（只记 ≥1s 的帧）。
    // 为什么：11:57:12 直播编导会话 8 条 urgent 同起点（1475~28036ms，name=self），
    //   longtask 只告诉「卡了多久」，不告诉「哪段脚本卡的」。long-animation-frame 的
    //   entry.scripts 是 Chromium 在条目里记好的脚本 URL 列表——即便回调被主线程
    //   饿住 28 秒才 flush，脚本归因仍随条目带回（第124轮切签排查已用同型观测器，
    //   craft/右栏切签流畅度量档）。没有归因，对 28 秒卡顿的「优化」只能靠猜。
    // 判据：只记 ≥URGENT_MS 的帧（<1s 的归因噪声大）；条目自带 scripts，不采样。
    try {
      const obsLaf = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          if (entry.duration < URGENT_MS) continue
          const scripts = Array.isArray(entry.scripts) ? entry.scripts : []
          const sample = {
            at: Date.now(),
            durationMs: Math.round(entry.duration),
            kind: 'long-animation-frame',
            name: entry.name,
            scripts: scripts
              .map((s) => (typeof s === 'string' ? s : String(s?.name || '')))
              .filter(Boolean)
              .slice(0, 8),
          }
          ring.push(sample)
          if (ring.length > RING_MAX) ring.shift()
          const line = `[longtask-laf] urgent ${sample.durationMs}ms scripts=${sample.scripts.join('|') || '(无脚本归因)'} at=${new Date(sample.at).toISOString()}`
          console.error(line, sample)
          persistFrontendLog('error', `${line} ${JSON.stringify(sample)}`)
        }
      })
      obsLaf.observe({ type: 'long-animation-frame', buffered: true })
    } catch {
      /* long-animation-frame 不支持（旧内核）则静默 */
    }
  }
} catch {
  /* longtask 不支持（旧内核）则静默 */
}

window.__dumpEvoflowLongtasks = () => ring.slice()
