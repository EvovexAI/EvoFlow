/**
 * 小V 语音全屏：干净三块 —— 聆听状态 / 最新用户输入 / AI 回复；
 * 右上角「对话」区走统一桥 V4SessionPaneBridge（与主聊 / 侧栏员工同一套）。
 * 全屏由 lib/xw-voice-mode.ts 驱动；surface=glass 仅皮肤差异。
 */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent as ReactMouseEvent } from 'react'
import { getState, subscribe } from '../../../components/global-assistant/assistant-store.js'
import {
  VOICE_CAPTURE_SESSION_BEGIN,
  VOICE_CAPTURE_SESSION_END,
  setPreferXiaomiVoice,
  subscribeXiaomiVoicePartial,
} from '../../../lib/background-voice-bridge.js'
import {
  stopAssistantVoicePlayback,
  VOICE_TRAY_STATE_EVENT,
  isConversationListeningActive,
} from '../../../lib/background-voice.js'
import {
  toggleXiaomiFramePipeline,
  isXiaomiFramePipelineActive,
  stopXiaomiFramePipeline,
  interruptXiaomiFrame,
} from '../../../lib/xiaomi-voice/index.js'
import { onSpeakingChange } from '../../../lib/speech-client.js'
import { subscribeVoiceLevels } from '../../../lib/voice-capture-service.js'
import { showRightStageBrowserUrl } from '../../../lib/right-stage/open-right-stage-browser.js'
import { rightStageStore } from '../../../lib/right-stage/right-stage-store.js'
import { notifyLayoutChromeChanged } from '../../../lib/layout-chrome.js'
import {
  isXwVoiceEnterAnimating,
  isXwVoiceMode,
  subscribeXwVoiceMode,
  XW_VOICE_ENTER_ANIM_MS,
} from '../../../lib/xw-voice-mode.js'
import { XiaomiV4Timeline } from '../../components/XiaomiV4Timeline.js'
import { VoicePlaybackDiagnostics } from '../../components/VoicePlaybackDiagnostics.js'
import { VoiceThinkingDiagnostics } from '../../components/VoiceThinkingDiagnostics.js'
import { XiaomiVoiceSummaryHost } from '../../components/XiaomiVoiceSummaryHost.js'
import { apiUrl } from '../../../lib/api-client.js'
import './xiaomi-voice-stage.css'

/**
 * 临时壳：用 public/xiaomi-voice-nn-v17.html（念念神经粒子球）替换旧点阵舞台视觉。
 * 旧 canvas / 底部文案区仍保留在树里，仅用 class 隐藏；关此开关即回退。
 * 退出/放大/对话浮层仍走 React chrome。
 */
const USE_NN_V17_SHELL = true
/** voice=1：页内玻璃面板让出对话槽，并向宿主 postMessage 几何 */
const NN_V17_SHELL_SRC = '/xiaomi-voice-nn-v17.html?voice=1&v=20261210g'

type NnSlotRect = { left: number; top: number; width: number; height: number }

/** 舞台只暴露三态：跟流式/播报接口对齐，别再拆「待命/识别/占用」。 */
type StageState = 'listen' | 'think' | 'speak'

/**
 * 右上角对话浮层：
 * - open（默认）：无标题栏，只露最新 2～3 行正文；悬停后再出「对话」头栏 + 完整时间线
 * - hidden：收成「对话」角标（悬停后点隐藏）
 */
type RecentPanelSize = 'open' | 'hidden'

const STATE_LABEL: Record<StageState, string> = {
  listen: '聆听',
  // 勿写成「思考」：会和设置里「关思考」(模型推理) 撞名；本态只是等模型出字。
  think: '生成中',
  speak: '播报',
}

/*
 * 状态色：值改指 CSS 令牌，明暗两套由样式表决定。
 * 直接写 hex 会在浅色主题下变成浅底浅字（10px 状态字几乎看不见）。
 */
const STATE_COLOR: Record<StageState, string> = {
  listen: 'var(--xws-state-listen, #4b6fa8)',
  think: 'var(--xws-state-think, #5a6f9a)',
  speak: 'var(--xws-state-speak, #5568a0)',
}

/** 点阵球默认配色（浅色主题蓝灰）；深色由 CSS 变量覆盖 */
const DOT_MAIN = '#5b7aa8'
const DOT_COOL = '#6b8ab0'
const DOT_CORE = '#3d5a80'
const DOT_COOL_CORE = '#4a6a90'
const LEVEL_BINS = 32

function isHostDarkTheme(): boolean {
  if (typeof document === 'undefined') return false
  const root = document.documentElement
  return root.dataset.theme === 'dark' || root.classList.contains('dark')
}

/** canvas 画不了 CSS 变量：从 .xws-root 读 --xws-dot* */
function readDotColors(el: Element | null): {
  main: string
  mainCore: string
  cool: string
  coolCore: string
  alphaBoost: number
} {
  const fallback = {
    main: DOT_MAIN,
    mainCore: DOT_CORE,
    cool: DOT_COOL,
    coolCore: DOT_COOL_CORE,
    alphaBoost: 1.35,
  }
  if (!el || typeof window === 'undefined') return fallback
  try {
    const cs = window.getComputedStyle(el)
    const pick = (name: string, fb: string) => String(cs.getPropertyValue(name) || '').trim() || fb
    const dark = isHostDarkTheme()
    return {
      main: pick('--xws-dot', fallback.main),
      mainCore: pick('--xws-dot-core', fallback.mainCore),
      cool: pick('--xws-dot-cool', fallback.cool),
      coolCore: pick('--xws-dot-cool-core', fallback.coolCore),
      alphaBoost: dark ? 1 : 1.45,
    }
  } catch {
    return fallback
  }
}

function extractUrl(reply: string): string {
  const m = String(reply || '').match(/https?:\/\/[^\s，。；、）)】\]"'）]+/i)
  return m ? m[0] : ''
}

export function XiaomiVoiceStage() {
  const [visible, setVisible] = useState(() => isXwVoiceMode())
  const [state, setState] = useState<StageState>('listen')
  const [transcript, setTranscript] = useState('')
  const [lastUser, setLastUser] = useState('')
  const [reply, setReply] = useState('')
  const [sessionKey, setSessionKey] = useState('')
  const [sessionActive, setSessionActive] = useState(false)
  /** 本轮语音全屏是否已发生过真实交互；刚打开待命时不挂右上角对话浮层。 */
  const [hasInteracted, setHasInteracted] = useState(false)
  /** 右上角对话浮层：open=悬停展开；hidden=角标。 */
  const [recentSize, setRecentSize] = useState<RecentPanelSize>('open')
  /**
   * 右侧 right-stage 是否开着。关着时语音域 CSS 会铺满整窗（真正「放大」）；
   * 开着时语音域固定左栏宽。本组件用按钮直接 collapse/expand store，不退出语音模式。
   */
  const [rightStageOpen, setRightStageOpen] = useState(() => rightStageStore.isOpen)
  /** P2 播报台账诊断面板 */
  const [ledgerOpen, setLedgerOpen] = useState(false)
  /** 思考 wire / 网关守卫调试 */
  const [thinkingDbgOpen, setThinkingDbgOpen] = useState(false)
  /** 顶栏「···」：台账 / 思考 / 展开摘要，默认收起 */
  const [chromeMoreOpen, setChromeMoreOpen] = useState(false)
  /** 递增 → 强制展开摘要面板（ChatSummaryPanel；模型/提示词在里面） */
  const [summaryExpandSignal, setSummaryExpandSignal] = useState(0)
  /** null=未知 false=关 true=开（最近一次厂商请求） */
  const [modelThinkingOn, setModelThinkingOn] = useState<boolean | null>(null)
  const [gatewayMode, setGatewayMode] = useState('')
  /** 当前会话模型（给思考调试面板用；顶栏不再铺开显示） */
  const [sessionModelId, setSessionModelId] = useState('')
  const [sessionModelLabel, setSessionModelLabel] = useState('')
  const [thinkingAlwaysOn, setThinkingAlwaysOn] = useState(false)
  const [wireModelId, setWireModelId] = useState('')
  const chromeMoreRef = useRef<HTMLDivElement | null>(null)
  const rootRef = useRef<HTMLDivElement | null>(null)
  const nnIframeRef = useRef<HTMLIFrameElement | null>(null)
  /** 念念玻璃面板 .pbody 槽：iframe 内坐标（iframe 铺满 root 时可直接当 overlay） */
  const [nnChatSlot, setNnChatSlot] = useState<NnSlotRect | null>(null)
  const [nnPortalSlot, setNnPortalSlot] = useState<NnSlotRect | null>(null)

  const liveRef = useRef({
    session: false,
    speaking: false,
    streaming: false,
    tray: '',
    continuousListen: false,
  })
  const stateSinceRef = useRef(0)
  const stateRef = useRef<StageState>('listen')
  const levelsRef = useRef<number[]>(new Array(LEVEL_BINS).fill(0))
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const parsedReplyRef = useRef('')
  const liveUserTextRef = useRef<HTMLParagraphElement | null>(null)
  const liveAiTextRef = useRef<HTMLParagraphElement | null>(null)

  // 念念壳：吃 iframe 汇报的玻璃面板 / 语音口几何，叠对话与状态
  useEffect(() => {
    if (!USE_NN_V17_SHELL || !visible) return
    const onMsg = (ev: MessageEvent) => {
      const data = ev.data
      if (!data || typeof data !== 'object') return
      if (data.type === 'nn-v17-voice-click') {
        // 页内麦克风：播报中则打断；听/生成只 toast（页内已提示）
        if (stateRef.current === 'speak' || liveRef.current.speaking) {
          void interruptXiaomiFrame()
          try {
            stopAssistantVoicePlayback()
          } catch {
            /* ignore */
          }
        }
        return
      }
      if (data.type !== 'nn-v17-slot') return
      const body = data.body
      if (
        body &&
        typeof body.left === 'number' &&
        typeof body.top === 'number' &&
        typeof body.width === 'number' &&
        typeof body.height === 'number' &&
        body.width > 40 &&
        body.height > 40
      ) {
        setNnChatSlot({
          left: body.left,
          top: body.top,
          width: body.width,
          height: body.height,
        })
      }
      const portal = data.portal
      if (
        portal &&
        typeof portal.left === 'number' &&
        typeof portal.top === 'number' &&
        typeof portal.width === 'number' &&
        typeof portal.height === 'number'
      ) {
        setNnPortalSlot({
          left: portal.left,
          top: portal.top,
          width: portal.width,
          height: portal.height,
        })
      }
    }
    window.addEventListener('message', onMsg)
    return () => window.removeEventListener('message', onMsg)
  }, [visible])

  // 念念壳：相位 / 本轮短句 / 全屏|半屏 同步到页内
  useEffect(() => {
    if (!USE_NN_V17_SHELL || !visible) return
    const win = nnIframeRef.current?.contentWindow
    if (!win) return
    const raw =
      state === 'speak' || state === 'think'
        ? String(reply || (state === 'think' ? '…' : '')).trim()
        : String(transcript || lastUser || '').trim()
    // 语音口只放短提示：播报/生成中不灌长文（对话板里已有）；听写取末 28 字
    const line =
      state === 'speak' || state === 'think'
        ? ''
        : raw.length > 28
          ? `…${raw.slice(-28)}`
          : raw
    const layout = rightStageOpen ? 'split' : 'full'
    try {
      win.postMessage(
        {
          type: 'nn-v17-voice-state',
          phase: state,
          label: STATE_LABEL[state],
          line,
          layout,
        },
        '*',
      )
    } catch {
      /* ignore */
    }
  }, [visible, state, reply, transcript, lastUser, rightStageOpen])

  useEffect(() => {
    stateRef.current = state
    stateSinceRef.current = Date.now()
    if (!visible) return
    // 舞台可见态变化 → 前端日志（聆听/播报/生成中… + 时间点）
    void import('../../../lib/xiaomi-voice/voice-file-log.js')
      .then(({ noteVoiceUiState }) => {
        noteVoiceUiState(state, { source: '语音舞台' })
      })
      .catch(() => {})
  }, [state, visible])

  // 会话模型：小V session context → 无则 primary；给语音面板一眼看清「在用谁」
  useEffect(() => {
    if (!visible) return
    let cancelled = false
    const syncModel = async () => {
      try {
        const { wsClient } = await import('../../../lib/ws-client.js')
        const sk = String(sessionKey || '').trim()
        const ctx = sk ? wsClient.getSessionContext?.(sk) || {} : {}
        let mid = String(
          (ctx as { modelName?: string; model_name?: string }).modelName ||
            (ctx as { model_name?: string }).model_name ||
            '',
        ).trim()
        if (!mid) {
          try {
            const { getPanelSettingsSync } = await import('../../../lib/panel-settings.js')
            const ps = getPanelSettingsSync?.() || {}
            mid = String(
              (ps as { lastSelectedModel?: string }).lastSelectedModel || '',
            ).trim()
          } catch {
            /* ignore */
          }
        }
        if (!mid) {
          try {
            const url = import.meta.env?.DEV
              ? '/api/models/primary'
              : apiUrl('/models/primary')
            const res = await fetch(url, { credentials: 'same-origin' })
            if (res.ok) {
              const j = (await res.json()) as { primary_model?: string; name?: string }
              mid = String(j?.primary_model || j?.name || '').trim()
            }
          } catch {
            /* ignore */
          }
        }
        if (!cancelled) setSessionModelId(mid)
      } catch {
        /* ignore */
      }
    }
    void syncModel()
    const t = window.setInterval(() => void syncModel(), 4000)
    return () => {
      cancelled = true
      window.clearInterval(t)
    }
  }, [visible, sessionKey])

  // 轮询：关思考守卫 + wire + 模型是否「强制开思考」
  useEffect(() => {
    if (!visible) return
    let cancelled = false
    const tick = async () => {
      try {
        const q = sessionModelId
          ? `?limit=3&model=${encodeURIComponent(sessionModelId)}`
          : '?limit=3'
        const url = import.meta.env?.DEV
          ? `/api/speech/thinking-debug${q}`
          : apiUrl(`/speech/thinking-debug${q}`)
        const res = await fetch(url, { credentials: 'same-origin' })
        if (!res.ok || cancelled) return
        const data = (await res.json()) as {
          model_thinking_on?: boolean | null
          probe?: { gateway_mode?: string; has_thinking_off_guard?: boolean }
          last?: { model?: string } | null
          model?: {
            display_name?: string
            id?: string
            thinking_always_on?: boolean
            thinking_default_mode?: string
            can_disable_thinking?: boolean
          } | null
          ui_note?: string
        }
        if (cancelled) return
        setModelThinkingOn(
          typeof data.model_thinking_on === 'boolean' ? data.model_thinking_on : null,
        )
        const mode = String(data.probe?.gateway_mode || '')
        const guard = data.probe?.has_thinking_off_guard === true
        setGatewayMode(guard ? mode || 'source' : mode === 'packaged' ? 'packaged·无守卫' : mode || '未知')
        const mi = data.model
        if (mi?.display_name || mi?.id) {
          setSessionModelLabel(String(mi.display_name || mi.id || ''))
          setThinkingAlwaysOn(mi.thinking_always_on === true)
        }
        const wm = String(data.last?.model || '').trim()
        if (wm) setWireModelId(wm)
      } catch {
        /* ignore */
      }
    }
    void tick()
    const t = window.setInterval(() => void tick(), 3000)
    return () => {
      cancelled = true
      window.clearInterval(t)
    }
  }, [visible, sessionModelId])

  const derive = useCallback(() => {
    const l = liveRef.current
    const tray = String(l.tray || '')
    // 只认三态，跟流式/播报接口：播报 > 思考(等模型/已发送) > 聆听
    let next: StageState = 'listen'
    if (l.speaking || tray === 'speaking') next = 'speak'
    else if (tray === 'processing' || tray === 'running' || l.streaming) next = 'think'
    setState((prev) => (prev === next ? prev : next))
  }, [])

  useEffect(() => {
    let frameStartTimer = 0
    let tries = 0
    const tryStart = () => {
      tries += 1
      // starting 中也要跳过：否则重派发会并行 start → 掐死共享 WS
      void import('../../../lib/xiaomi-voice/pipeline-client.js').then((pipe) => {
        if (!isXwVoiceMode()) return
        if (isXiaomiFramePipelineActive() || pipe.isXiaomiFramePipelineStarting?.()) return
        void toggleXiaomiFramePipeline({
          onTrayState: (s: string) => {
            liveRef.current.tray = isXiaomiFramePipelineActive() ? s : ''
            derive()
          },
        }).then((ok) => {
          if (!ok && tries < 3 && isXwVoiceMode()) window.setTimeout(tryStart, 900)
        })
      })
    }
    const scheduleFrameStart = () => {
      if (frameStartTimer) {
        window.clearTimeout(frameStartTimer)
        frameStartTimer = 0
      }
      setPreferXiaomiVoice(true)
      const kick = () => {
        if (!isXwVoiceMode()) return
        void import('../../../lib/xiaomi-voice/voice-file-log.js')
          .then((m) => m.noteWakeMilestone?.('stage_try_start_frame'))
          .catch(() => {})
        tryStart()
      }
      // 仅弧形展开中 defer；已在语音态重进立即开 Frame
      if (isXwVoiceEnterAnimating()) {
        frameStartTimer = window.setTimeout(kick, XW_VOICE_ENTER_ANIM_MS + 24)
      } else {
        kick()
      }
    }
    // 组件常在 enter 事件之后才挂上：mount 时若已是语音态，主动开 Frame
    if (isXwVoiceMode()) scheduleFrameStart()
    const unsub = subscribeXwVoiceMode((on) => {
      setVisible(on)
      if (on) {
        scheduleFrameStart()
      } else {
        if (frameStartTimer) {
          window.clearTimeout(frameStartTimer)
          frameStartTimer = 0
        }
        liveRef.current.tray = ''
        liveRef.current.continuousListen = false
        liveRef.current.speaking = false
        void import('../../../lib/background-voice.js')
          .then((m) => m.shutdownXiaomiVoiceRuntime?.())
          .catch(() => {
            if (isXiaomiFramePipelineActive()) stopXiaomiFramePipeline()
          })
        setTranscript('')
        setLastUser('')
        setReply('')
        setHasInteracted(false)
        setRecentSize('open')
        setState('listen')
      }
    })
    return () => {
      if (frameStartTimer) window.clearTimeout(frameStartTimer)
      unsub()
    }
  }, [derive])

  useEffect(() => {
    const sync = () => setRightStageOpen(rightStageStore.isOpen)
    sync()
    return rightStageStore.subscribe(sync)
  }, [])

  useEffect(() => {
    const onBegin = () => {
      liveRef.current.session = true
      setSessionActive(true)
      setTranscript(String(getState().draft || ''))
      derive()
    }
    const onEnd = (ev: Event) => {
      liveRef.current.session = false
      setSessionActive(false)
      const cancelled = Boolean((ev as CustomEvent<{ cancelled?: boolean }>)?.detail?.cancelled)
      if (!cancelled) {
        const draft = String(getState().draft || '').trim()
        if (draft) setLastUser(draft)
      }
      // 定稿后清掉听写草稿，中间区与右上角都改用已发送的 user 句
      setTranscript('')
      derive()
    }
    window.addEventListener(VOICE_CAPTURE_SESSION_BEGIN, onBegin as EventListener)
    window.addEventListener(VOICE_CAPTURE_SESSION_END, onEnd as EventListener)
    return () => {
      window.removeEventListener(VOICE_CAPTURE_SESSION_BEGIN, onBegin as EventListener)
      window.removeEventListener(VOICE_CAPTURE_SESSION_END, onEnd as EventListener)
    }
  }, [derive])

  useEffect(() => {
    const onTray = (ev: Event) => {
      const s = String((ev as CustomEvent<{ state?: string }>).detail?.state || '')
      // 正在播报时忽略 continuous 打来的「聆听/空闲」，避免舞台闪回聆听
      const speakingNow =
        liveRef.current.speaking ||
        liveRef.current.tray === 'speaking' ||
        stateRef.current === 'speak'
      if (speakingNow && (s === 'recording' || s === 'idle')) {
        return
      }
      liveRef.current.tray = s
      if (s === 'speaking' || s === 'processing') {
        // 发送进思考 / 开播：中间「你」区空出来，勿继续挂上轮用户句
        setTranscript('')
        setLastUser('')
      }
      if (s === 'recording') {
        liveRef.current.continuousListen = true
        // 播报结束回到聆听：听写草稿应已空（开播时清过）；勿回灌 lastUser
        if (stateRef.current === 'speak' && !liveRef.current.streaming) {
          setTranscript('')
          setLastUser('')
        }
      }
      if (s === 'idle') liveRef.current.continuousListen = false
      derive()
    }
    window.addEventListener(VOICE_TRAY_STATE_EVENT, onTray as EventListener)
    try {
      if (isConversationListeningActive()) {
        liveRef.current.continuousListen = true
        if (!liveRef.current.tray) liveRef.current.tray = 'recording'
        derive()
      }
    } catch {
      /* ignore */
    }
    return () => window.removeEventListener(VOICE_TRAY_STATE_EVENT, onTray as EventListener)
  }, [derive])

  useEffect(() => {
    const off = onSpeakingChange((v: boolean) => {
      liveRef.current.speaking = v
      if (v) {
        // 本地真正开播：清掉上一轮用户输入，舞台只留 AI 播报区
        setTranscript('')
        setLastUser('')
      }
      derive()
    })
    return () => {
      off()
    }
  }, [derive])

  useEffect(
    () =>
      subscribeVoiceLevels((levels: number[]) => {
        if (!Array.isArray(levels) || !levels.length) return
        const arr = levelsRef.current
        for (let i = 0; i < arr.length; i++) {
          const v = Number(levels[Math.floor((i / arr.length) * levels.length)])
          if (Number.isFinite(v)) arr[i] += (Math.max(0, Math.min(1, v)) - arr[i]) * 0.35
        }
      }),
    [],
  )

  /* 球面点阵：随聆听电平 / 思考 / 播报呼吸；不再挂女孩立绘 */
  useEffect(() => {
    if (!visible) return
    const canvas = canvasRef.current
    const box = canvas?.parentElement
    if (!canvas || !box) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    let cancelled = false
    let raf = 0
    let dpr = Math.min(2, window.devicePixelRatio || 1)
    const resize = () => {
      dpr = Math.min(2, window.devicePixelRatio || 1)
      const w = box.clientWidth
      const h = box.clientHeight
      if (w > 0 && h > 0) {
        canvas.width = Math.round(w * dpr)
        canvas.height = Math.round(h * dpr)
        canvas.style.width = `${w}px`
        canvas.style.height = `${h}px`
      }
    }
    resize()
    const ro = new ResizeObserver(resize)
    ro.observe(box)
    const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches === true
    const N = 360
    let themeObserverRef: MutationObserver | null = null
    const bootTimer = window.setTimeout(() => {
      if (cancelled) return
      const pts: Array<{
        x: number
        y: number
        z: number
        sz: number
        ph: number
        cool: boolean
        lv: number
      }> = []
      const GA = Math.PI * (3 - Math.sqrt(5))
      for (let i = 0; i < N; i++) {
        const y0 = 1 - (2 * (i + 0.5)) / N
        const r0 = Math.sqrt(Math.max(0, 1 - y0 * y0))
        const phi = i * GA
        pts.push({
          x: Math.cos(phi) * r0,
          y: y0,
          z: Math.sin(phi) * r0,
          sz: 0.8 + Math.random() * 0.9,
          ph: Math.random() * Math.PI * 2,
          cool: Math.random() < 0.16,
          lv: Math.floor(Math.random() * LEVEL_BINS),
        })
      }
      const sprites = new Map<string, HTMLCanvasElement>()
      let dotColors = readDotColors(box)
      const sprite = (color: string, coreColor: string) => {
        const key = `${color}|${coreColor}`
        let cv = sprites.get(key)
        if (!cv) {
          cv = document.createElement('canvas')
          cv.width = 12
          cv.height = 12
          const g = cv.getContext('2d')
          if (g) {
            const rg = g.createRadialGradient(6, 6, 0, 6, 6, 6)
            rg.addColorStop(0, coreColor)
            rg.addColorStop(0.35, color)
            rg.addColorStop(1, 'transparent')
            g.fillStyle = rg
            g.beginPath()
            g.arc(6, 6, 6, 0, Math.PI * 2)
            g.fill()
          }
          sprites.set(key, cv)
        }
        return cv
      }
      const themeObserver = new MutationObserver(() => {
        const next = readDotColors(box)
        if (
          next.main === dotColors.main &&
          next.cool === dotColors.cool &&
          next.mainCore === dotColors.mainCore &&
          next.coolCore === dotColors.coolCore &&
          next.alphaBoost === dotColors.alphaBoost
        ) {
          return
        }
        dotColors = next
        sprites.clear()
      })
      themeObserver.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ['class', 'data-theme'],
      })
      themeObserverRef = themeObserver
      let energy = 0.06
      let mouth = 0
      let rotY = 0
      let rotX = -0.22
      let last = performance.now()
      const frame = (t: number) => {
        if (cancelled) return
        raf = requestAnimationFrame(frame)
        const dt = Math.min(50, t - (last || t))
        last = t
        const W = canvas.width
        const H = canvas.height
        if (!W || !H) return
        const st = stateRef.current
        const levels = levelsRef.current
        const motionScale = reduceMotion ? 0.35 : 1
        let target: number
        if (st === 'listen') {
          let sum = 0
          for (let i = 0; i < levels.length; i++) sum += levels[i]
          target = 0.3 + (sum / levels.length) * 0.8
        } else if (st === 'think') target = 0.32 + 0.12 * Math.sin(t * 0.004)
        else target = 0.28 + 0.06 * Math.abs(Math.sin(t * 0.0038))
        energy += (target - energy) * 0.07
        if (st === 'speak') {
          const breath = 0.5 + 0.5 * Math.sin(t * 0.0032)
          mouth += (breath - mouth) * 0.045
        } else mouth += (0 - mouth) * 0.12

        ctx.globalCompositeOperation = 'destination-out'
        ctx.fillStyle = st === 'speak' ? 'rgba(0,0,0,.28)' : 'rgba(0,0,0,.4)'
        ctx.fillRect(0, 0, W, H)
        ctx.globalCompositeOperation = 'source-over'

        const cx = W / 2
        const cy = H * 0.42
        const R = Math.min(W, H) * 0.22
        const rotSpd =
          st === 'think'
            ? 0.00058
            : st === 'speak'
              ? 0.00008
              : st === 'listen'
                ? 0.00014 + energy * 0.00014
                : 0.00005
        rotY += rotSpd * dt * motionScale
        const tiltBase =
          st === 'think'
            ? Math.sin(t * 0.0012) * 0.42 - 0.2
            : st === 'speak'
              ? Math.sin(t * 0.0004) * 0.06 - 0.2
              : Math.sin(t * 0.00032) * 0.16 - 0.22
        rotX += (tiltBase - rotX) * 0.05
        const cosY = Math.cos(rotY)
        const sinY = Math.sin(rotY)
        const cosX = Math.cos(rotX)
        const sinX = Math.sin(rotX)
        const F = 3.2
        const LX = -0.48
        const LY = -0.68
        const LZ = -0.55
        const spMain = sprite(dotColors.main, dotColors.mainCore)
        const spCool = sprite(dotColors.cool, dotColors.coolCore)
        const speakScale = st === 'speak' ? 1 + mouth * 0.035 : 1
        for (let i = 0; i < pts.length; i++) {
          const p = pts[i]
          const theta = Math.acos(Math.max(-1, Math.min(1, p.y)))
          let r = 1
          if (st === 'speak') r = speakScale
          else if (st === 'listen') r += (levels[p.lv] || 0) * 0.06 + Math.sin(t * 0.005 + p.ph) * 0.012
          else if (st === 'think') r = 0.72 + Math.sin(theta * 3 + t * 0.003) * 0.05
          else r += Math.sin(t * 0.0012) * 0.025
          const rr = r * R
          const x1 = p.x * cosY + p.z * sinY
          const z1 = -p.x * sinY + p.z * cosY
          const y2 = p.y * cosX - z1 * sinX
          const z2 = p.y * sinX + z1 * cosX
          const bright = Math.max(0, x1 * LX + y2 * LY + z2 * LZ)
          const shade = 0.18 + 0.82 * bright
          const persp = F / (F + z2 * r)
          const X = cx + x1 * rr * persp
          const Y = cy + y2 * rr * persp
          const frontness = Math.max(0, Math.min(1, (persp - 0.72) / 0.8))
          const sz = p.sz * dpr * (0.72 + 0.42 * frontness) * (dotColors.alphaBoost > 1 ? 1.08 : 1)
          let al = (0.16 + 0.52 * frontness) * shade * dotColors.alphaBoost
          if (st === 'speak') al = Math.min(0.92, al + mouth * 0.06)
          else if (st === 'listen') al = Math.min(0.98, al + energy * 0.16)
          ctx.globalAlpha = Math.min(0.98, al)
          ctx.drawImage(p.cool ? spCool : spMain, X - sz, Y - sz, sz * 2, sz * 2)
        }
        ctx.globalAlpha = 1
      }
      raf = requestAnimationFrame(frame)
    }, XW_VOICE_ENTER_ANIM_MS + 40)
    return () => {
      cancelled = true
      window.clearTimeout(bootTimer)
      cancelAnimationFrame(raf)
      ro.disconnect()
      themeObserverRef?.disconnect()
      themeObserverRef = null
    }
  }, [visible])

  /* ASR partial 直推左侧「你」；右上角对话区由 V4 时间线自己跟随 */
  useEffect(() => {
    return subscribeXiaomiVoicePartial((text) => {
      const t = String(text || '')
      // 思考/播报中忽略迟到 partial，避免把已清掉的上一轮用户句又灌回来（叠加）
      const holdCaption =
        liveRef.current.speaking ||
        liveRef.current.tray === 'speaking' ||
        liveRef.current.tray === 'processing' ||
        stateRef.current === 'speak' ||
        stateRef.current === 'think'
      if (holdCaption) {
        if (!t.trim()) {
          setTranscript('')
          setLastUser('')
        }
        return
      }
      setTranscript(t)
      if (t.trim()) setLastUser(t)
      liveRef.current.continuousListen = true
      if (!liveRef.current.tray) liveRef.current.tray = 'recording'
      derive()
    })
  }, [derive])

  useEffect(() => {
    const sync = () => {
      const s = getState()
      liveRef.current.streaming = !!s.streaming
      // 右上角 V4 时间线要用同一个会话：sessionKey 变了要跟着换
      const sk = String(s.sessionKey || '').trim()
      setSessionKey((prev) => (prev === sk ? prev : sk))
      const listeningLive =
        liveRef.current.session ||
        liveRef.current.tray === 'recording' ||
        stateRef.current === 'listen'
      // 仅聆听中跟 draft；思考/播报时中间区与右上角都用已落库的 messages，避免 ASR 草稿抢字
      if (listeningLive && !s.streaming) {
        const d = String(s.draft || '')
        setTranscript(d)
        if (d.trim()) setLastUser(d)
      }
      const msgs = Array.isArray(s.messages) ? s.messages : []
      let liveReply = ''
      let liveUser = ''
      for (let i = msgs.length - 1; i >= 0; i--) {
        const m = msgs[i] as { role?: string; text?: string; pending?: boolean }
        if (!liveReply && m?.role === 'assistant') {
          liveReply = String(m.text || '').trim()
          // 空 pending 气泡别把上一轮完整回复清掉（中间区会闪空，和右上角不同步）
          if (liveReply || !m.pending) {
            setReply(liveReply)
          }
          if (liveReply && liveReply !== parsedReplyRef.current) {
            parsedReplyRef.current = liveReply
            const url = extractUrl(liveReply)
            if (url) showRightStageBrowserUrl(url)
          }
          continue
        }
        if (m?.role === 'user') {
          liveUser = String(m.text || '').trim()
          break
        }
      }
      // 已发送的 user 句：思考期可回填中间「你」区；播报中勿回灌（开播已清，等本轮输出）
      const speakingNow =
        liveRef.current.speaking ||
        liveRef.current.tray === 'speaking' ||
        stateRef.current === 'speak'
      if (liveUser && !speakingNow) setLastUser(liveUser)
      derive()
    }
    sync()
    const unsub = subscribe(sync)
    return () => {
      unsub()
    }
  }, [derive])

  const onTopbarDoubleClick = useCallback((e: ReactMouseEvent<HTMLElement>) => {
    if ((e.target as HTMLElement).closest('[data-tauri-no-drag],button')) return
    void import('@tauri-apps/api/window').then(({ getCurrentWindow }) => void getCurrentWindow().toggleMaximize())
  }, [])

  const onInterrupt = useCallback(() => {
    if (stateRef.current !== 'speak' && !liveRef.current.speaking) return
    void interruptXiaomiFrame()
    try {
      stopAssistantVoicePlayback()
    } catch {
      /* ignore */
    }
  }, [])

  const showUser = useMemo(() => {
    // 聆听：只显示当前听写（空=等开口）；勿回退 lastUser，否则上一轮用户句清不掉
    // 思考：暂留已发送句，方便对照「我在等什么」
    // 播报：必须空 —— 上一轮用户输入应已清掉，中间区等本轮 AI 输出
    if (state === 'listen') return transcript
    if (state === 'speak') return ''
    return lastUser
  }, [state, transcript, lastUser])

  /*
   * 真实对话闩：只认用户开口 / AI 思考·播报。
   * 勿用 sessionActive——进场连上 Frame 就会 true，会立刻半屏（用户看到「打开就是半屏」）。
   * 一旦出现过就 latch；退出语音模式时清零。
   */
  useEffect(() => {
    if (!visible || hasInteracted) return
    const liveTurn =
      Boolean(String(transcript || '').trim()) ||
      Boolean(String(lastUser || '').trim()) ||
      Boolean(String(reply || '').trim()) ||
      state === 'think' ||
      state === 'speak'
    if (liveTurn) setHasInteracted(true)
  }, [visible, hasInteracted, state, transcript, lastUser, reply])

  // 念念壳：对话板已撤；平台工具开签仍可由既有 right-stage 流程半屏，这里不再为「有对话」强开右栏。
  useEffect(() => {
    if (visible) return
    setHasInteracted(false)
    setNnChatSlot(null)
    setNnPortalSlot(null)
  }, [visible])

  const stColor = STATE_COLOR[state]
  // 勿写「待命」：与员工/看板待命撞名；语音全屏打开就是在听
  const stateWord = STATE_LABEL[state]
  // 念念壳：对话板已撤；非念念壳仍用右上角近期浮层
  const showRecent = !USE_NN_V17_SHELL && hasInteracted
  /** 右侧关着 = 语音域已铺满整窗。 */
  const voiceExpanded = !rightStageOpen

  /* 长文在框内滚：流式/听写时贴底，始终看见最新一句 */
  useEffect(() => {
    const el = liveAiTextRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [reply])
  useEffect(() => {
    const el = liveUserTextRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [showUser])

  const toggleVoiceExpand = useCallback(() => {
    if (rightStageStore.isOpen) {
      // 放大：只收右侧栏，不退出语音模式（CSS 会让 .xw-voice-host 铺满）
      rightStageStore.collapse()
      notifyLayoutChromeChanged('xw-voice-expand')
    } else {
      rightStageStore.expand()
      notifyLayoutChromeChanged('xw-voice-shrink')
    }
  }, [])

  // 顶栏「···」点外部 / Esc 收起
  useEffect(() => {
    if (!chromeMoreOpen) return
    const onDown = (e: MouseEvent) => {
      if (!chromeMoreRef.current?.contains(e.target as Node)) setChromeMoreOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setChromeMoreOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [chromeMoreOpen])

  if (!visible) return null

  return (
    <div
      ref={rootRef}
      className={`xws-root xws-clean xws-${state} xw-voice-host${voiceExpanded ? ' is-voice-expanded' : ''}${
        USE_NN_V17_SHELL ? ' is-nn-v17' : ''
      }${USE_NN_V17_SHELL && !voiceExpanded ? ' is-nn-split' : ''}`}
      style={{ '--xws-state': stColor } as CSSProperties}
    >
      {USE_NN_V17_SHELL ? (
        <iframe
          ref={nnIframeRef}
          className="xws-nn-shell"
          src={NN_V17_SHELL_SRC}
          title="小V语音壳 · 神经粒子球"
          onLoad={() => {
            try {
              nnIframeRef.current?.contentWindow?.postMessage({ type: 'nn-v17-request-slot' }, '*')
            } catch {
              /* ignore */
            }
          }}
        />
      ) : null}

      {/* 念念壳：中间对话板已去掉，只留球 + 球下语音条（页内 HTML） */}

      {/*
        WebView2 不吃父级 data-tauri-drag-region 继承：必须单独挂一条顶栏拖动带。
        语音全屏会藏掉 .react-chat-header，没有这条就没法拖窗。
      */}
      <div
        className="xws-drag-strip"
        data-tauri-drag-region=""
        title="拖动窗口 · 双击最大化"
        onDoubleClick={onTopbarDoubleClick}
      />
      {/*
        顶栏极简：退出 / 放大 +「···」收纳台账·思考·摘要。
        模型与提示词走右上摘要小圆圈（ChatSummaryPanel），不再铺长条。
      */}
      <div className="xws-chrome-top" data-tauri-no-drag="">
        <button
          type="button"
          className="xws-exit"
          onClick={() => {
            void import('../../../lib/xiaomi-voice-close.js').then((m) =>
              m.closeXiaomiVoice({ reason: 'button' }),
            )
          }}
          aria-label="退出语音"
          title="退出语音"
        >
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
            <path
              d="M4 4l8 8M12 4l-8 8"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.6"
              strokeLinecap="round"
            />
          </svg>
        </button>
        <button
          type="button"
          className="xws-expand"
          onClick={toggleVoiceExpand}
          aria-label={voiceExpanded ? '缩小语音区' : '放大语音区'}
          title={voiceExpanded ? '缩小（打开右侧面板）' : '放大（关闭右侧，语音铺满）'}
        >
          {voiceExpanded ? (
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
              <path
                d="M3 9h4v4M13 7H9V3M7 9 3.5 12.5M9 7l3.5-3.5"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          ) : (
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
              <path
                d="M3 6V3h3M13 6V3H10M3 10v3h3M13 10v3h-3"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          )}
        </button>
        <div className="xws-chrome-more" ref={chromeMoreRef}>
          <button
            type="button"
            className={`xws-more-btn${chromeMoreOpen ? ' is-on' : ''}${
              thinkingAlwaysOn || modelThinkingOn === true || String(gatewayMode).includes('无守卫')
                ? ' is-warn'
                : ''
            }`}
            onClick={() => {
              setLedgerOpen(false)
              setThinkingDbgOpen(false)
              setChromeMoreOpen((v) => !v)
            }}
            aria-label="更多"
            aria-expanded={chromeMoreOpen}
            aria-haspopup="menu"
            title={[
              '更多：模型与状态 / 台账 / 思考调试',
              sessionModelLabel || sessionModelId
                ? `模型 ${sessionModelLabel || sessionModelId}`
                : '',
              thinkingAlwaysOn
                ? '此模型思考关不掉'
                : modelThinkingOn === true
                  ? '思考开'
                  : modelThinkingOn === false
                    ? '思考关'
                    : '',
            ]
              .filter(Boolean)
              .join('\n')}
          >
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
              <circle cx="3.5" cy="8" r="1.4" fill="currentColor" />
              <circle cx="8" cy="8" r="1.4" fill="currentColor" />
              <circle cx="12.5" cy="8" r="1.4" fill="currentColor" />
            </svg>
          </button>
          {chromeMoreOpen ? (
            <div className="xws-more-menu" role="menu" aria-label="语音更多">
              <button
                type="button"
                role="menuitem"
                className="xws-more-item"
                onClick={() => {
                  setChromeMoreOpen(false)
                  setLedgerOpen(false)
                  setThinkingDbgOpen(false)
                  setSummaryExpandSignal((n) => n + 1)
                }}
              >
                <span>模型与状态</span>
                <span className="xws-more-item-sub">
                  {sessionModelLabel || sessionModelId || '摘要面板'}
                </span>
              </button>
              <button
                type="button"
                role="menuitem"
                className={`xws-more-item${ledgerOpen ? ' is-on' : ''}`}
                onClick={() => {
                  setChromeMoreOpen(false)
                  setThinkingDbgOpen(false)
                  setLedgerOpen(true)
                }}
              >
                播报台账
              </button>
              <button
                type="button"
                role="menuitem"
                className={`xws-more-item${thinkingDbgOpen ? ' is-on' : ''}${
                  thinkingAlwaysOn || modelThinkingOn === true ? ' is-warn' : ''
                }`}
                onClick={() => {
                  setChromeMoreOpen(false)
                  setLedgerOpen(false)
                  setThinkingDbgOpen(true)
                }}
              >
                <span>思考调试</span>
                <span className="xws-more-item-sub">
                  {[
                    thinkingAlwaysOn
                      ? '关不掉'
                      : modelThinkingOn === true
                        ? '开'
                        : modelThinkingOn === false
                          ? '关'
                          : null,
                    gatewayMode || null,
                    wireModelId && wireModelId !== sessionModelId ? `wire:${wireModelId}` : null,
                  ]
                    .filter(Boolean)
                    .join(' · ') || '…'}
                </span>
              </button>
            </div>
          ) : null}
        </div>
      </div>

      <VoicePlaybackDiagnostics open={ledgerOpen} onClose={() => setLedgerOpen(false)} />
      <VoiceThinkingDiagnostics open={thinkingDbgOpen} onClose={() => setThinkingDbgOpen(false)} />

      {/* 右上角摘要气泡：复用主聊 ChatSummaryPanel（智能体/工具/调试） */}
      {sessionKey ? (
        <XiaomiVoiceSummaryHost sessionKey={sessionKey} expandSignal={summaryExpandSignal} />
      ) : null}

      {/*
        右上角「对话」区 = V4 时间线。
        默认矮窗只露最新 2～3 行；悬停/聚焦拉高看全；标题栏可隐藏成角标。
      */}
      {showRecent ? (
        recentSize === 'hidden' ? (
          <button
            type="button"
            className="xws-recent-chip"
            data-tauri-no-drag=""
            onClick={() => setRecentSize('open')}
            aria-label="显示对话"
            title="显示对话"
          >
            对话
          </button>
        ) : (
          <aside
            className="xws-recent xws-recent--timeline"
            data-tauri-no-drag=""
            aria-label="对话"
          >
            <header className="xws-recent-head">
              <span className="xws-recent-title">对话</span>
              <div className="xws-recent-actions">
                <button
                  type="button"
                  className="xws-recent-btn"
                  onClick={() => setRecentSize('hidden')}
                  aria-label="隐藏对话"
                  title="隐藏"
                >
                  <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
                    <path
                      d="M4 4l8 8M12 4l-8 8"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.5"
                      strokeLinecap="round"
                    />
                  </svg>
                </button>
              </div>
            </header>
            <div className="xws-recent-body xws-recent-body--timeline">
              {sessionKey ? (
                <XiaomiV4Timeline sessionKey={sessionKey} surface="glass" embedded />
              ) : (
                <div className="xws-recent-empty">对话与工具会出现在这里</div>
              )}
            </div>
          </aside>
        )
      ) : null}

      {/* 旧点阵舞台：nn-v17 壳开启时 CSS 隐藏，代码先留着方便回退 */}
      <div
        className="xws-stage"
        onClick={onInterrupt}
        title={state === 'speak' ? '点击打断' : undefined}
        aria-hidden={USE_NN_V17_SHELL || undefined}
      >
        <canvas ref={canvasRef} className="xws-canvas" aria-hidden="true" />
      </div>

      {/* 底部焦点区：大号状态词 + 实时用户/AI 文本 */}
      <div className="xws-focus" data-tauri-no-drag="" aria-hidden={USE_NN_V17_SHELL || undefined}>
        <div className={`xws-status${state === 'listen' ? ' is-live' : ''}`} aria-live="polite">
          {state === 'listen' ? <span className="xws-state-dot" aria-hidden="true" /> : null}
          <span className="xws-status-word">{stateWord}</span>
        </div>
        <div className="xws-live-user">
          <p ref={liveUserTextRef} className="xws-live-text">
            {showUser || '…'}
          </p>
        </div>
        <div className="xws-live-ai">
          <p ref={liveAiTextRef} className="xws-live-text">
            {reply || (state === 'think' ? '…' : '')}
          </p>
        </div>
      </div>
    </div>
  )
}
