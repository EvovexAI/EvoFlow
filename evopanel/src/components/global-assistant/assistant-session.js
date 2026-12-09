/**
 * 小V全局助手会话：后端 SQLite chat session + 内存消息镜像
 * session agent = xiaomi；key 持久化在 localStorage
 */
import { api } from '../../lib/tauri-api.js'
import { wsClient } from '../../lib/ws-client.js'
import { patchState, getState } from './assistant-store.js'
import { extractPageContext, collectXiaomiPageSnapshot } from './assistant-context.js'
import { emitPageLiveRefresh } from '../../lib/page-live-refresh.js'
import {
  applyXiaomiAgUiProcessEvent,
  applyXiaomiClassicToolEvent,
} from './xiaomi-stream-tools.js'
import {
  applyAgUiEvent,
  emptyAgUiTurnState,
  projectAgUiToStreamTurnFields,
  timelineWithOpenAgUiAssistantText,
  timelineWithOpenAgUiReasoning,
} from '../../react/lib/agui-turn-reducer.js'
import { formatTurnDurationStr } from '../../react/lib/turn-timing.js'
import { normalizeAssistantSegmentTimelineOrder } from '../../lib/chat-normalize.js'

const LS_SESSION = 'evopanel_xiaomi_assistant_session_key'
export const XIAOMI_AGENT = 'xiaomi'
/** 小V 会话固定关闭思考（前端 context + 后端 hard guard）。
 * reasoning_effort 用 minimal（勿写 minimum）：Volc 归一化把非 minimal/none 当「开思考」。 */
const XIAOMI_THINKING_OFF = Object.freeze({
  thinking_enabled: false,
  thinking_type: 'disabled',
  reasoning_effort: 'minimal',
})
export const XIAOMI_SESSION_TITLE = '小V · 全局助手'

let _unsubEvent = null
let _activeRunId = ''
/** 已封存的 runId：RUN_FINISHED / final / completed 可能连发，只收尾一次，避免气泡/回复×3 */
let _sealedRunId = ''
/** @type {import('../../react/lib/agui-turn-reducer.js').AgUiTurnState | null} */
let _aguiTurn = null
/** 当前轮开始时间（ms）；0 = 无运行中的轮。供小V面板流式时长/活动标签展示 */
let _runStartedAtMs = 0
/** 语音唤醒发起的一轮：流式正文同步到 TTS */
let _voiceReplyPending = false
let _voiceSpeechSyncedPlain = ''
/** 本轮已切到 Frame 喂入，只需停一次 legacy，避免每个 delta 都 barge */
let _voiceFrameTookOver = false
/** 工具日志去重 */
/** @type {Set<string>} */
let _voiceLoggedTools = new Set()
/** 语音发问近义去重：Frame turn_end 与 continuous 迟到句常差几个字 */
let _lastVoiceSendNorm = ''
let _lastVoiceSendAtMs = 0
/** 放宽到 12s：ASR 越听越长的同轮延长句不应打断正在生成的回复 */
const VOICE_SEND_DEDUPE_MS = 12000

/** @param {string} text */
function _normalizeVoiceSendText(text) {
  return String(text || '')
    .replace(/[\s\u3000]+/g, '')
    .replace(/[，。！？、,.!?;；：:"""''（）()【】\[\]…—\-]/g, '')
    .toLowerCase()
}

/**
 * 两句是否同属一轮 ASR 变体（包含 / 前缀延长 / 短编辑距离）。
 * @param {string} a
 * @param {string} b
 */
function _isNearDuplicateVoiceText(a, b) {
  const x = _normalizeVoiceSendText(a)
  const y = _normalizeVoiceSendText(b)
  if (!x || !y) return false
  if (x === y) return true
  if (x.includes(y) || y.includes(x)) return true
  const shorter = x.length <= y.length ? x : y
  const longer = x.length <= y.length ? y : x
  // 「在吗？大概…」→「大概…聊天界面」类前缀延长
  if (shorter.length >= 4 && longer.startsWith(shorter)) return true
  let shared = 0
  while (shared < shorter.length && shorter[shared] === longer[shared]) shared += 1
  if (shared >= 8 && shared >= Math.floor(shorter.length * 0.55)) return true
  // 短句：允许差 1～2 字（「发送两次」vs「发送了两次」）
  if (longer.length <= 4) return false
  let i = 0
  let j = 0
  let miss = 0
  while (i < longer.length && j < shorter.length) {
    if (longer[i] === shorter[j]) {
      i++
      j++
      continue
    }
    miss++
    if (miss > 2) return false
    // 优先跳过长串多出来的字
    if (longer.length - i > shorter.length - j) i++
    else j++
  }
  miss += longer.length - i + (shorter.length - j)
  return miss <= 2
}

/** 对话/工具进度写入「语音播报」前端日志（方便对照发问→接口→回复） */
function _voiceChatLog(stage, message, detailOrOpts) {
  const detail =
    detailOrOpts != null && typeof detailOrOpts === 'object' && !Array.isArray(detailOrOpts)
      ? detailOrOpts.detail
      : detailOrOpts
  void import('../../lib/xiaomi-voice/voice-file-log.js')
    .then(({ voiceFeLog, formatVoiceLocalTs }) => {
      const at = typeof formatVoiceLocalTs === 'function' ? ` at=${formatVoiceLocalTs()}` : ''
      voiceFeLog(
        stage || '对话',
        `${message}${at}`,
        detail != null && detail !== '' ? { detail: String(detail) } : {},
      )
    })
    .catch(() => {})
}

/** 当前轮开始时间（ms）；0 表示没有运行中的轮 */
export function getXiaomiRunStartedAtMs() {
  return _runStartedAtMs
}

/**
 * @param {{ voiceInitiated?: boolean }} [opts]
 */
async function xiaomiShouldSpeak() {
  try {
    const { getVoiceReplyEnabled } = await import('../../lib/panel-settings.js')
    const { shouldArmVoiceReply } = await import('../../lib/voice-reply-mode.js')
    const { shouldXiaomiVoiceReply, xiaomiVoiceReplySnapshot, xiaomiVoiceLog } = await import(
      '../../lib/xiaomi-voice-defaults.js',
    )
    const settingsOn = shouldArmVoiceReply(getVoiceReplyEnabled())
    const snap = xiaomiVoiceReplySnapshot(settingsOn)
    xiaomiVoiceLog('shouldSpeak?', snap)
    return snap.speak
  } catch (e) {
    console.warn('[xiaomi-voice] shouldSpeak check failed', e)
    return false
  }
}

/**
 * 仅当 Frame session/管线真正在跑时走 Frame TTS。
 * 不能只凭语音全屏（xwVoice）：常听 continuous 可在全屏下工作而 Frame 从未启动，
 * 否则正文会一直「暂存」却无人冲刷 → 静音（见 10:59 日志）。
 */
async function _preferXiaomiFrameTts() {
  try {
    const {
      isXiaomiFrameSessionActive,
      isXiaomiFramePipelineActive,
      isXiaomiFrameSessionConnecting,
    } = await import('../../lib/xiaomi-voice/index.js')
    if (isXiaomiFrameSessionActive() || isXiaomiFramePipelineActive()) return true
    if (typeof isXiaomiFrameSessionConnecting === 'function' && isXiaomiFrameSessionConnecting()) {
      return true
    }
  } catch {
    /* ignore */
  }
  return false
}

async function _stopLegacyVoicePlayback() {
  try {
    // 只清 legacy 队列 / speech-session，不要 barge Frame（arm 时 Frame 正是目标通路）
    const {
      stopAssistantSpeech,
      resetStreamingSpeechQueue,
    } = await import('../../lib/speech-client.js')
    stopAssistantSpeech()
    resetStreamingSpeechQueue()
    const { notifySpeechSessionBargeIn } = await import('../../lib/speech-session-client.js')
    notifySpeechSessionBargeIn()
  } catch {
    /* ignore */
  }
}

async function armXiaomiVoiceReply(opts = {}) {
  _voiceReplyPending = true
  _voiceSpeechSyncedPlain = ''
  _voiceFrameTookOver = false
  try {
    const { xiaomiVoiceLog } = await import('../../lib/xiaomi-voice-defaults.js')
    if (!(await xiaomiShouldSpeak())) {
      _voiceReplyPending = false
      xiaomiVoiceLog('arm: SKIP — 本轮不朗读（设置关且非语音全屏/唤醒）')
      return
    }
    // 本轮播报 TRACE：语音路径若 turn_end 已对齐则沿用；文本路径新开一轮
    try {
      const { beginVoiceTrace, getVoiceTrace, voiceFeLog } = await import(
        '../../lib/xiaomi-voice/voice-file-log.js',
      )
      const existing = getVoiceTrace()
      if (opts.voiceInitiated && existing) {
        voiceFeLog('会话', `语音 arm 沿用 TRACE=${existing}`)
      } else {
        beginVoiceTrace({
          reason: opts.voiceInitiated ? '语音提问 arm' : '文本/其它 arm',
        })
      }
    } catch {
      /* ignore */
    }

    // Pipecat 对齐：流式正文 → 后端 SentenceAgg → 有序 TTS → 前端只播音频。
    // 禁止再走 legacy HTTP 逐句队列（已证实会双合同句 / NotSupportedError 风暴）。
    try {
      const { connectXiaomiFrameSession, isXiaomiFrameSessionActive } = await import(
        '../../lib/xiaomi-voice/index.js',
      )
      if (!isXiaomiFrameSessionActive()) {
        xiaomiVoiceLog('arm: 连接 Frame session（Pipecat 路径）…')
        await connectXiaomiFrameSession()
      }
    } catch (e) {
      xiaomiVoiceLog('arm: Frame session 连接失败', e?.message || e)
    }

    if (await _preferXiaomiFrameTts()) {
      try {
        const {
          resetXiaomiFrameAssistantFeed,
          stashXiaomiFrameAssistantPending,
          flushXiaomiFrameAssistantStash,
        } = await import('../../lib/xiaomi-voice/index.js')
        resetXiaomiFrameAssistantFeed()
        stashXiaomiFrameAssistantPending('', { final: false })
        // 若 arm 前已有迟到 stash，连上后立刻冲（避免首轮静音）
        flushXiaomiFrameAssistantStash?.()
      } catch {
        /* ignore */
      }
      await _stopLegacyVoicePlayback()
      _voiceFrameTookOver = true
      xiaomiVoiceLog('arm: Frame runtime — assistant_delta → 后端分句 TTS（禁止 legacy HTTP 正文）')
      return
    }

    // Frame 不可用：宁可不播正文，也不回落 legacy 队列（效果更差、还会打爆 TTS）。
    // 固定句「在呢」仍走 voice-fixed-sfx / httpOnly，与此无关。
    await _stopLegacyVoicePlayback()
    _voiceReplyPending = false
    xiaomiVoiceLog('arm: ABORT — Frame 未就绪，跳过本轮正文播报（不回落 legacy HTTP）')
  } catch (e) {
    _voiceReplyPending = false
    console.warn('[xiaomi-voice] arm failed', e)
  }
}

function clearXiaomiVoiceReply() {
  if (_voiceReplyPending) {
    void import('../../lib/xiaomi-voice-defaults.js')
      .then(({ xiaomiVoiceLog }) => xiaomiVoiceLog('clear: pending=false'))
      .catch(() => {})
  }
  _voiceReplyPending = false
  _voiceSpeechSyncedPlain = ''
  _voiceFrameTookOver = false
}

export { clearXiaomiVoiceReply }

function syncXiaomiVoiceSpeech(fullText, { final = false } = {}) {
  if (!_voiceReplyPending) {
    void import('../../lib/xiaomi-voice-defaults.js')
      .then(({ xiaomiVoiceDebug }) =>
        xiaomiVoiceDebug('sync skip: pending=false len=', String(fullText || '').length),
      )
      .catch(() => {})
    return
  }
  const body = String(fullText || '')
  // Pipecat：前端只喂累计正文；切句 / TTS / 播报顺序全在后端 Frame。
  // 禁止再 enqueueVoiceStreamSpeech（legacy HTTP 队列）。
  void import('../../lib/xiaomi-voice/index.js')
    .then(
      async ({
        isXiaomiFrameSessionActive,
        isXiaomiFrameSessionConnecting,
        connectXiaomiFrameSession,
        feedXiaomiFrameAssistant,
        stashXiaomiFrameAssistantPending,
      }) => {
        if (isXiaomiFrameSessionActive()) {
          if (!_voiceFrameTookOver) {
            _voiceFrameTookOver = true
            void _stopLegacyVoicePlayback()
          }
          feedXiaomiFrameAssistant(body, { final })
          if (final) clearXiaomiVoiceReply()
          return
        }
        if (
          typeof isXiaomiFrameSessionConnecting === 'function' &&
          isXiaomiFrameSessionConnecting()
        ) {
          stashXiaomiFrameAssistantPending(body, { final })
          if (final) clearXiaomiVoiceReply()
          return
        }
        // 迟到流：再抢一次连接；连上前先暂存，绝不回落 legacy
        stashXiaomiFrameAssistantPending(body, { final })
        try {
          await connectXiaomiFrameSession()
        } catch {
          /* ignore */
        }
        // 关键：connecting 期间 final 已 stash 时，连上后若不冲刷 → 有字无声（台账也空）
        if (isXiaomiFrameSessionActive()) {
          if (!_voiceFrameTookOver) {
            _voiceFrameTookOver = true
            void _stopLegacyVoicePlayback()
          }
          try {
            const { flushXiaomiFrameAssistantStash } = await import(
              '../../lib/xiaomi-voice/index.js',
            )
            flushXiaomiFrameAssistantStash?.()
          } catch {
            feedXiaomiFrameAssistant(body, { final })
          }
        } else {
          void import('../../lib/xiaomi-voice-defaults.js')
            .then(({ xiaomiVoiceLog }) =>
              xiaomiVoiceLog(
                'sync: Frame 仍不可用 — 正文已暂存但无法播报（检查 gateway /speech/session）',
                { len: body.length, final: !!final },
              ),
            )
            .catch(() => {})
        }
        if (final) clearXiaomiVoiceReply()
      },
    )
    .catch((e) => console.warn('[xiaomi-voice] sync failed', e))
}

function readStoredSessionKey() {
  try {
    return String(localStorage.getItem(LS_SESSION) || '').trim()
  } catch {
    return ''
  }
}

function writeStoredSessionKey(key) {
  try {
    if (key) localStorage.setItem(LS_SESSION, key)
    else localStorage.removeItem(LS_SESSION)
  } catch {
    /* ignore */
  }
}

/**
 * Flatten LangChain / wire content (string | blocks | nested) to plain text.
 * Never String(object) — that yields "[object Object]".
 * @param {unknown} content
 * @returns {string}
 */
export function contentToPlainText(content) {
  if (content == null) return ''
  if (typeof content === 'string') return content
  if (typeof content === 'number' || typeof content === 'boolean') return String(content)
  if (Array.isArray(content)) {
    return content
      .map((b) => {
        if (b == null) return ''
        if (typeof b === 'string') return b
        if (typeof b !== 'object') return String(b)
        const t = /** @type {Record<string, unknown>} */ (b)
        if (typeof t.text === 'string') return t.text
        if (typeof t.content === 'string') return t.content
        if (Array.isArray(t.content)) return contentToPlainText(t.content)
        return ''
      })
      .join('')
  }
  if (typeof content === 'object') {
    const o = /** @type {Record<string, unknown>} */ (content)
    if (typeof o.text === 'string') return o.text
    if (typeof o.content === 'string') return o.content
    if (Array.isArray(o.content)) return contentToPlainText(o.content)
    return ''
  }
  return ''
}

/**
 * Extract display text from a history / transcript row.
 * @param {unknown} m
 * @returns {string}
 */
export function msgText(m) {
  if (!m || typeof m !== 'object') return ''
  const row = /** @type {Record<string, unknown>} */ (m)
  const fromContent = contentToPlainText(row.content)
  if (fromContent.trim()) return fromContent
  const cj = row.contentJson ?? row.content_json
  if (cj && typeof cj === 'object') {
    const fromCj = contentToPlainText(/** @type {Record<string, unknown>} */ (cj).content)
    if (fromCj.trim()) return fromCj
  }
  if (typeof row.text === 'string') return row.text
  if (typeof row.message === 'string') return row.message
  if (row.message && typeof row.message === 'object') {
    return contentToPlainText(/** @type {Record<string, unknown>} */ (row.message).content)
  }
  return ''
}

/**
 * Extract text from a ws chat event payload (delta / final / completed).
 * Wire format puts body in `message.content` as [{ type:'text', text }].
 * @param {Record<string, unknown>} p
 * @returns {string}
 */
export function payloadAssistantText(p) {
  if (!p || typeof p !== 'object') return ''
  if (typeof p.content === 'string') return p.content
  if (Array.isArray(p.content)) return contentToPlainText(p.content)
  if (typeof p.text === 'string') return p.text
  if (typeof p.delta === 'string') return p.delta
  const msg = p.message
  if (typeof msg === 'string') return msg
  if (msg && typeof msg === 'object') {
    return contentToPlainText(/** @type {Record<string, unknown>} */ (msg).content)
  }
  return ''
}

function historyToUiMessages(rows) {
  const out = []
  for (const m of Array.isArray(rows) ? rows : []) {
    const role = String(m.role || m.type || '').toLowerCase()
    if (role !== 'user' && role !== 'human' && role !== 'assistant' && role !== 'ai') continue
    const text = stripInjectedPageContext(msgText(m)).trim()
    if (!text) continue
    out.push({
      id: String(m.id || m.message_id || `${role}-${out.length}`),
      role: role === 'user' || role === 'human' ? 'user' : 'assistant',
      text,
      kind: 'text',
      createdAt: m.created_at || m.timestamp || '',
      fromBackend: true,
    })
  }
  return out
}

/** Strip legacy "（系统上下文…）" suffix previously appended into user message body. */
export function stripInjectedPageContext(text) {
  return String(text || '')
    .replace(/\n*\s*（系统上下文，仅供理解指代：[^）]*）\s*$/u, '')
    .replace(/\n*\s*\(系统上下文，仅供理解指代：[^\)]*\)\s*$/u, '')
    .trimEnd()
}

/**
 * 解析 session→thread 并预热 V4 帧订阅（对齐主对话 warmEvoflowV4Session）。
 * @param {string} sessionKey
 * @param {{ hintThreadId?: string }} [opts]
 * @returns {Promise<string>} threadId
 */
export async function bindXiaomiV4Thread(sessionKey, opts = {}) {
  const key = String(sessionKey || '').trim()
  if (!key) return ''
  let tid = ''
  try {
    tid = String(
      (await wsClient.resolveSessionThreadId?.(key, {
        hintThreadId: opts.hintThreadId || undefined,
      })) ||
        wsClient.getSessionThreadId?.(key) ||
        '',
    ).trim()
  } catch {
    tid = String(wsClient.getSessionThreadId?.(key) || '').trim()
  }
  if (tid) {
    try {
      const { warmEvoflowV4Session } = await import('../../react/v4/V4StreamRowsBridge.js')
      warmEvoflowV4Session(tid)
    } catch {
      /* ignore */
    }
    // 通知 XiaomiChatThread 立刻换 sessionId（不只靠轮询）
    try {
      window.dispatchEvent(
        new CustomEvent('evopanel:session-thread-rebound', {
          detail: { sessionKey: key, oldThreadId: '', threadId: tid },
        }),
      )
    } catch {
      /* ignore */
    }
  }
  return tid
}

/**
 * Ensure backend session for 小V; optionally load transcript into store.messages.
 * @param {{ reloadHistory?: boolean }} [opts] reloadHistory 默认 true；发送路径传 false 避免每轮先拉历史拖慢发送
 * @returns {Promise<string>} sessionKey
 */
export async function ensureXiaomiSession(opts = {}) {
  const reloadHistory = opts.reloadHistory !== false
  let key = String(getState().sessionKey || readStoredSessionKey() || '').trim()
  /** @type {string} */
  let hintThreadId = ''

  // 发送热路径：会话已在 store 绑定则直接返回，避免每条消息先 Get/UpdateContext
  if (key && String(getState().sessionKey || '').trim() === key && !reloadHistory) {
    return key
  }

  if (key) {
    try {
      const row = await api.chatSessionsGet(key)
      const sk = String(row?.sessionKey || row?.key || key).trim()
      if (sk) {
        key = sk
        hintThreadId = String(row?.threadId || row?.thread_id || '').trim()
        await api.chatUpdateContext(key, {
          agent_name: XIAOMI_AGENT,
          agent_id: XIAOMI_AGENT,
          use_claude_code_chat: false,
          xiaomi_global_assistant: true,
          ...XIAOMI_THINKING_OFF,
        }).catch(() => {})
      }
    } catch {
      key = ''
    }
  }

  if (!key) {
    const row = await api.chatSessionsCreate(XIAOMI_AGENT, {
      title: XIAOMI_SESSION_TITLE,
      ensureThread: false,
      context: {
        agent_name: XIAOMI_AGENT,
        agent_id: XIAOMI_AGENT,
        xiaomi_global_assistant: true,
        memory_enabled: true,
        ...XIAOMI_THINKING_OFF,
      },
    })
    key = String(row?.sessionKey || row?.key || '').trim()
    hintThreadId = String(row?.threadId || row?.thread_id || '').trim()
    if (!key) throw new Error('创建小V会话失败')
  }

  writeStoredSessionKey(key)
  patchState({ sessionKey: key }, { persistUi: true })

  if (reloadHistory) {
    const hist = await api.chatHistory(key, 80).catch(() => ({ messages: [] }))
    const messages = historyToUiMessages(hist?.messages || [])
    patchState({ messages })
    // V4 只认 thread：无论有无本地镜像消息，都必须 resolve/ensure thread 再预热，
    // 否则右栏重开时会一直 connecting、历史空白。
    let tid = await bindXiaomiV4Thread(key, { hintThreadId })
    if (!tid) {
      try {
        tid = String((await wsClient.ensureChatThread(key)) || '').trim()
      } catch {
        tid = ''
      }
      if (tid) await bindXiaomiV4Thread(key, { hintThreadId: tid })
    }
  }
  return key
}

function isXiaomiRunSealed(runId) {
  const rid = String(runId || '').trim()
  return !!(rid && _sealedRunId && _sealedRunId === rid)
}

function markXiaomiRunStarted(runId) {
  const rid = String(runId || '').trim()
  // 已封存本轮：迟到的 RUN_STARTED / run_started 绝不能再把 streaming 拉回 true（发送钮会卡在停止）
  if (isXiaomiRunSealed(rid)) return
  // 同一 run 的 run_started / RUN_STARTED 双到：勿再推一条空助手
  if (rid && _activeRunId && _activeRunId === rid && _aguiTurn) {
    return
  }
  _activeRunId = rid || _activeRunId
  _sealedRunId = ''
  _voiceLoggedTools = new Set()
  // 发送占位路径已先记录起点；这里只兜底非 send 发起的 run
  if (!_runStartedAtMs) _runStartedAtMs = Date.now()
  _aguiTurn = emptyAgUiTurnState(String(rid || _activeRunId || ''))
  _voiceChatLog('对话', `RUN_STARTED run=${rid || '(无id)'}`, `streaming=true`)
  const messages = [...(getState().messages || [])]
  let last = messages[messages.length - 1]
  if (last && last.role === 'assistant' && (last.pending || last.streaming || !String(last.text || '').trim())) {
    last.runId = rid || last.runId
    last.pending = true
    last.streaming = true
    if (!last.text || last.text === '小V处理中…') last.text = ''
    if (!Array.isArray(last.tools)) last.tools = []
    if (last.reasoning == null) last.reasoning = ''
    last.segments = []
    last.reasoningPreview = ''
    last.systemActivity = '正在处理'
    last.aguiTurn = _aguiTurn
    messages[messages.length - 1] = { ...last }
  } else if (last && last.role === 'assistant' && last.streaming) {
    // 已在流式中：只换 runId / agui 状态，不新开气泡
    last.runId = rid || last.runId
    last.aguiTurn = _aguiTurn
    messages[messages.length - 1] = { ...last }
  } else {
    messages.push({
      id: `asst-${rid || Date.now()}`,
      role: 'assistant',
      text: '',
      kind: 'text',
      runId: rid,
      pending: true,
      streaming: true,
      tools: [],
      reasoning: '',
      segments: [],
      reasoningPreview: '',
      systemActivity: '正在处理',
      aguiTurn: _aguiTurn,
    })
  }
  patchState({ messages: [...messages], streaming: true })
}

/**
 * 把主对话同款 AG-UI 投影写回当前流式气泡（供 MessageRow 复用）。
 */
function syncXiaomiLiveFromAgui() {
  if (!_aguiTurn) return
  // 本轮已封存：禁止再写 streaming:true（RUN_FINISHED 后迟到帧曾把发送钮卡成停止）
  if (isXiaomiRunSealed(_aguiTurn.runId || _activeRunId)) return
  const proj = projectAgUiToStreamTurnFields(_aguiTurn)
  const timeline = normalizeAssistantSegmentTimelineOrder(
    timelineWithOpenAgUiReasoning(
      timelineWithOpenAgUiAssistantText(proj.timeline, _aguiTurn),
      _aguiTurn,
    ),
  )
  const messages = [...(getState().messages || [])]
  let last = messages[messages.length - 1]
  if (!last || last.role !== 'assistant') {
    last = {
      id: `asst-${_activeRunId || Date.now()}`,
      role: 'assistant',
      text: '',
      kind: 'text',
      runId: _activeRunId,
      pending: true,
      streaming: true,
      tools: [],
      reasoning: '',
    }
    messages.push(last)
  }
  const openText = String(proj.openText || '')
  if (openText) {
    last.text = openText
    last.pending = false
  } else if (last.pending || last.text === '小V处理中…') {
    last.text = ''
    last.pending = !proj.tools.length && !proj.reasoningPreview
  }
  last.tools = proj.tools
  last.segments = timeline
  last.reasoningPreview = proj.reasoningPreview || ''
  last.reasoningSegments = proj.reasoningSegments || []
  last.reasoning = proj.reasoningPreview || last.reasoning || ''
  last.systemActivity = proj.systemActivity || (last.streaming ? '正在处理' : null)
  last.aguiTurn = _aguiTurn
  last.streaming = true
  last.runId = _activeRunId || last.runId
  patchState({ messages: [...messages], streaming: true })
  if (openText) syncXiaomiVoiceSpeech(openText)
  // 语音全屏无 V4 时间线：platform 结果在此旁路拉开右栏（文件/进度/浏览器）
  if (Array.isArray(last.tools) && last.tools.length) {
    void import('../../lib/xiaomi-voice/platform-auto-open.js')
      .then((m) => m.maybeAutoOpenXiaomiPlatformTools?.(last.tools))
      .catch(() => {})
  }
}

/**
 * 把工具 / 思考增量挂到当前流式助手气泡（classic 回退路径）。
 * @param {{ tools?: unknown[], reasoningDelta?: string }} patch
 */
function patchXiaomiLiveProcess(patch) {
  const messages = [...(getState().messages || [])]
  let last = messages[messages.length - 1]
  if (!last || last.role !== 'assistant') {
    last = {
      id: `asst-${_activeRunId || Date.now()}`,
      role: 'assistant',
      text: '',
      kind: 'text',
      runId: _activeRunId,
      pending: true,
      streaming: true,
      tools: [],
      reasoning: '',
    }
    messages.push(last)
  }
  if (Array.isArray(patch.tools)) {
    last.tools = patch.tools
    for (const t of patch.tools) {
      const name = String(t?.name || t?.tool || t?.id || '').trim()
      const status = String(t?.status || t?.state || '').trim()
      const key = `${name}|${status}`
      if (name && !_voiceLoggedTools.has(key)) {
        _voiceLoggedTools.add(key)
        _voiceChatLog('对话', `工具 ${name}${status ? ` (${status})` : ''}`)
      }
    }
  }
  if (patch.reasoningDelta) {
    last.reasoning = `${String(last.reasoning || '')}${patch.reasoningDelta}`
    last.reasoningPreview = last.reasoning
  }
  last.pending = false
  last.streaming = true
  patchState({ messages: [...messages], streaming: true })
  if (Array.isArray(last.tools) && last.tools.length) {
    void import('../../lib/xiaomi-voice/platform-auto-open.js')
      .then((m) => m.maybeAutoOpenXiaomiPlatformTools?.(last.tools))
      .catch(() => {})
  }
}

/** Append one assistant text piece (classic delta or AG-UI TEXT_MESSAGE_CONTENT). */
function appendXiaomiAssistantPiece(piece, runId) {
  const text = String(piece || '')
  if (!text) return
  // 已封存本轮则忽略迟到 delta（否则会再拼出「第二遍/第三遍」）
  const rid = String(runId || _activeRunId || '').trim()
  if (rid && _sealedRunId && _sealedRunId === rid) return
  if (!getState().streaming && _sealedRunId) return

  const messages = [...(getState().messages || [])]
  let last = messages[messages.length - 1]
  // 流式中只改尾行，不要因 runId 字符串不一致再 push（曾导致同轮多气泡）
  if (!last || last.role !== 'assistant') {
    last = {
      id: `asst-${rid || Date.now()}`,
      role: 'assistant',
      text: '',
      kind: 'text',
      runId: rid,
      streaming: true,
      pending: false,
    }
    messages.push(last)
  }
  if (last.pending || last.text === '小V处理中…') {
    last.text = ''
    last.pending = false
  }
  last.runId = rid || last.runId
  last.streaming = true
  last.text = `${last.text || ''}${text}`
  messages[messages.length - 1] = { ...last }
  patchState({ messages: [...messages], streaming: true })
  syncXiaomiVoiceSpeech(last.text)
}

function finishXiaomiAssistantRun(runId, finalText) {
  const rid = String(runId || _activeRunId || '').trim()
  // AG-UI RUN_FINISHED + classic final + completed 常连发三次：同一 run 只封一次
  if (rid && _sealedRunId && _sealedRunId === rid) {
    // 幂等：若迟到路径曾把 streaming 拉回 true，这里再清一次
    if (getState().streaming) patchState({ streaming: false })
    return
  }
  if (!getState().streaming && !_activeRunId && !_aguiTurn) {
    return
  }
  if (rid) _sealedRunId = rid

  const durStartMs = _runStartedAtMs
  const durSec = durStartMs ? Math.max(0, Math.round((Date.now() - durStartMs) / 1000)) : 0
  const turnDurationStr = durSec >= 1 ? formatTurnDurationStr(durSec) : ''
  const messages = [...(getState().messages || [])]
  let last = messages[messages.length - 1]
  const incoming = String(finalText || '').trim()
  const sealedAgui = _aguiTurn

  // 只更新已有助手尾行，绝不再 push 新气泡（重复 finish / runId 不一致时曾造出「回三遍」）
  if (last && last.role === 'assistant') {
    const streamed = String(last.text || '').trim()
    if (incoming && (!streamed || incoming.length >= streamed.length || incoming.includes(streamed.slice(0, 48)))) {
      last.text = incoming
    } else if (last.pending || last.text === '小V处理中…') {
      last.text = incoming || streamed
    }
    last.pending = false
    last.streaming = false
    if (turnDurationStr) last.durationStr = turnDurationStr
    if (sealedAgui && !last.aguiTurn) last.aguiTurn = sealedAgui
    if (rid) last.runId = rid
    syncXiaomiVoiceSpeech(last.text || '', { final: true })
    messages[messages.length - 1] = { ...last }
  } else {
    clearXiaomiVoiceReply()
  }

  const sealedText = String(last?.text || incoming || '').trim()
  _voiceChatLog(
    '对话',
    `RUN_FINISHED run=${rid || '(无id)'} 回复 ${sealedText.length} 字` +
      (turnDurationStr ? ` 耗时=${turnDurationStr}` : ''),
    sealedText.slice(0, 120),
  )
  _activeRunId = ''
  _aguiTurn = null
  _runStartedAtMs = 0
  patchState({ messages: [...messages], streaming: false })
  try {
    const ctx = extractPageContext()
    const domains = ctx.module ? [String(ctx.module)] : []
    emitPageLiveRefresh({
      domains,
      source: 'xiaomi',
      reason: 'xiaomi-run-finished',
      soft: true,
    })
  } catch {
    /* ignore */
  }
  // V4 以帧管线为准，不再回灌 history（回灌易叠出重复助手行）
}

function failXiaomiAssistantRun(errText) {
  clearXiaomiVoiceReply()
  const err = String(errText || '生成失败').trim()
  _voiceChatLog('错误', `RUN_ERROR：${err.slice(0, 200)}`)
  const messages = [...(getState().messages || [])]
  const last = messages[messages.length - 1]
  if (last && last.role === 'assistant' && (last.pending || last.streaming)) {
    messages.pop()
  }
  messages.push({
    id: `err-${Date.now()}`,
    role: 'system',
    text: err,
    kind: 'error',
  })
  _activeRunId = ''
  _aguiTurn = null
  _runStartedAtMs = 0
  patchState({ messages, streaming: false })
}

/**
 * RUN_FINISHED 时从 AG-UI turn 收割已封存助手正文（含 empty-turn-notice）。
 * 气泡 last.text 常仍为空：ensureEmptyTurnNotice 只写进 _aguiTurn.messages。
 * @param {import('../../react/lib/agui-turn-reducer.js').AgUiTurnState | null | undefined} turn
 * @returns {string}
 */
function harvestAguiAssistantPlain(turn) {
  if (!turn) return ''
  try {
    const proj = projectAgUiToStreamTurnFields(turn)
    const open = String(proj?.openText || '').trim()
    if (open) return open
    const msgs = turn.messages
    if (msgs && typeof msgs.values === 'function') {
      let best = ''
      for (const m of msgs.values()) {
        if (!m || m.role !== 'assistant') continue
        const c = String(m.content || '').trim()
        if (c.length > best.length) best = c
      }
      if (best) return best
    }
  } catch {
    /* ignore */
  }
  return ''
}

/**
 * AG-UI wire (default stream_format): text arrives as agui_event TEXT_MESSAGE_CONTENT,
 * not classic state=delta. Extract the piece for the panel bubble.
 * @param {Record<string, unknown>} aguiEvent
 * @returns {string}
 */
export function aguiAssistantTextPiece(aguiEvent) {
  if (!aguiEvent || typeof aguiEvent !== 'object') return ''
  const t = String(aguiEvent.type || '').trim()
  if (t !== 'TEXT_MESSAGE_CONTENT') return ''
  return typeof aguiEvent.delta === 'string' ? aguiEvent.delta : ''
}

export function bindXiaomiStreamListener() {
  if (_unsubEvent) return
  _unsubEvent = wsClient.onEvent((msg) => {
    if (!msg || msg.event !== 'chat') return
    const p = msg.payload || {}
    const sk = String(p.sessionKey || '').trim()
    const mine = String(getState().sessionKey || '').trim()
    if (!mine || sk !== mine) return

    const st = String(p.state || '').trim()
    const runId = String(p.runId || '').trim()

    if (st === 'run_started') {
      if (isXiaomiRunSealed(runId)) return
      markXiaomiRunStarted(runId)
      return
    }

    // Default wire is AG-UI：整轮事件走主对话同一套 reducer → MessageRow
    if (st === 'agui_event') {
      const ev = p.aguiEvent && typeof p.aguiEvent === 'object' ? p.aguiEvent : {}
      const t = String(ev.type || '').trim()
      const aguiRunId = String(ev.runId || runId || '').trim()
      if (t === 'RUN_STARTED') {
        if (isXiaomiRunSealed(aguiRunId)) return
        markXiaomiRunStarted(aguiRunId)
        return
      }
      if (t === 'RUN_ERROR') {
        const err =
          typeof ev.message === 'string'
            ? ev.message
            : typeof ev.error === 'string'
              ? ev.error
              : '生成失败'
        failXiaomiAssistantRun(err)
        _aguiTurn = null
        return
      }
      // 本轮已封存：忽略一切迟到帧（否则会 markXiaomiRunStarted / sync 把 streaming 又拉真）
      if (isXiaomiRunSealed(aguiRunId || runId)) {
        if (t === 'RUN_FINISHED') {
          // 幂等收尾：若 UI 仍显示停止，再清一次 streaming
          if (getState().streaming) patchState({ streaming: false })
        }
        return
      }
      if (!_aguiTurn) {
        if (!_activeRunId && aguiRunId) markXiaomiRunStarted(aguiRunId)
        else if (!_aguiTurn) _aguiTurn = emptyAgUiTurnState(aguiRunId || _activeRunId || '')
      }
      try {
        _aguiTurn = applyAgUiEvent(_aguiTurn, /** @type {any} */ (ev))
      } catch (e) {
        console.warn('[xiaomi] applyAgUiEvent', e)
        // 回退：至少保留工具过程
        const live = getState().messages || []
        const last = live[live.length - 1]
        const curTools = Array.isArray(last?.tools) ? last.tools : []
        const applied = applyXiaomiAgUiProcessEvent(ev, curTools)
        if (applied.changed || applied.reasoningDelta) {
          patchXiaomiLiveProcess({
            tools: applied.changed ? applied.tools : undefined,
            reasoningDelta: applied.reasoningDelta,
          })
        }
        if (t === 'TEXT_MESSAGE_CONTENT') {
          const piece = aguiAssistantTextPiece(ev)
          if (piece) appendXiaomiAssistantPiece(piece, aguiRunId || runId)
        }
        if (t === 'RUN_FINISHED') {
          const live2 = getState().messages || []
          const last2 = live2[live2.length - 1]
          const bubble2 = String(last2?.text || '').trim()
          finishXiaomiAssistantRun(
            aguiRunId || runId,
            bubble2 || harvestAguiAssistantPlain(_aguiTurn),
          )
        }
        return
      }
      // RUN_FINISHED：先封存，勿再 sync（sync 会 streaming:true，抵消 finish）
      // 空回合：气泡常无字，但 reducer 已 ensureEmptyTurnNotice → 从 AG-UI 收割提示去 TTS
      if (t === 'RUN_FINISHED') {
        const live = getState().messages || []
        const last = live[live.length - 1]
        const bubble = String(last?.text || '').trim()
        finishXiaomiAssistantRun(
          aguiRunId || runId,
          bubble || harvestAguiAssistantPlain(_aguiTurn),
        )
        return
      }
      syncXiaomiLiveFromAgui()
      // 同轮多段正文：一段正文结束 / 下一轮工具开始 → 立刻冲刷上一段去 TTS，
      // 不要等整轮 RUN_FINISHED（否则工具后的第二段常被「非前缀」丢掉，只听到第一段）
      if (_voiceReplyPending && (t === 'TEXT_MESSAGE_END' || t === 'TOOL_CALL_START')) {
        void import('../../lib/xiaomi-voice/index.js')
          .then((m) => {
            m.flushXiaomiFrameAssistantSegment?.(
              t === 'TEXT_MESSAGE_END' ? 'text-end' : 'tool-start',
            )
          })
          .catch(() => {})
      }
      return
    }

    // classic：工具 / 推理也进过程层
    if (st === 'reasoning' || st === 'tool' || st === 'tool_result' || st === 'tool_call') {
      if (isXiaomiRunSealed(runId)) return
      const live = getState().messages || []
      const last = live[live.length - 1]
      const curTools = Array.isArray(last?.tools) ? last.tools : []
      const applied = applyXiaomiClassicToolEvent(st, p, curTools)
      if (applied.changed || applied.reasoningDelta) {
        if (!_activeRunId && runId) markXiaomiRunStarted(runId)
        patchXiaomiLiveProcess({
          tools: applied.changed ? applied.tools : undefined,
          reasoningDelta: applied.reasoningDelta,
        })
      }
      return
    }

    if (st === 'delta') {
      if (isXiaomiRunSealed(runId)) return
      const piece = payloadAssistantText(p)
      if (piece) appendXiaomiAssistantPiece(piece, runId)
      return
    }

    if (st === 'final' || st === 'completed') {
      // 默认 wire 已是 AG-UI：正文以 RUN_FINISHED 封存；classic final/completed 只作兜底且同 run 幂等
      finishXiaomiAssistantRun(runId || _activeRunId, payloadAssistantText(p).trim())
      return
    }

    if (st === 'error' || st === 'failed') {
      failXiaomiAssistantRun(p.error || (typeof p.message === 'string' ? p.message : '') || '生成失败')
      return
    }

    if (st === 'aborted') {
      clearXiaomiVoiceReply()
      const messages = [...(getState().messages || [])]
      const last = messages[messages.length - 1]
      if (last && last.role === 'assistant' && last.pending) {
        messages.pop()
      } else if (last && last.streaming) {
        last.pending = false
        last.streaming = false
      }
      if (runId || _activeRunId) _sealedRunId = String(runId || _activeRunId)
      _activeRunId = ''
      _aguiTurn = null
      _runStartedAtMs = 0
      patchState({ messages: [...messages], streaming: false })
    }
  })
}

export function unbindXiaomiStreamListener() {
  if (_unsubEvent) {
    try {
      _unsubEvent()
    } catch {
      /* ignore */
    }
    _unsubEvent = null
  }
}

/**
 * @param {{ onlyIfRicher?: boolean }} [opts]
 *   onlyIfRicher：收尾后调用——库侧必须比 live 更完整才合并，绝不拿缺正文的 hist 覆盖 live。
 */
async function reloadXiaomiHistoryQuiet(opts = {}) {
  const onlyIfRicher = !!opts.onlyIfRicher
  const key = String(getState().sessionKey || '').trim()
  if (!key) return
  if (getState().streaming) return
  try {
    const hist = await api.chatHistory(key, 80)
    const messages = historyToUiMessages(hist?.messages || [])
    if (!messages.length) return
    const live = getState().messages || []
    const liveAsst = [...live].reverse().find((m) => m && m.role === 'assistant')
    const histAsst = [...messages].reverse().find((m) => m && m.role === 'assistant')
    const liveLen = String(liveAsst?.text || '').trim().length
    const histLen = String(histAsst?.text || '').trim().length
    const liveHasProcess =
      !!liveAsst &&
      ((Array.isArray(liveAsst.segments) && liveAsst.segments.length > 0) ||
        (Array.isArray(liveAsst.tools) && liveAsst.tools.length > 0) ||
        !!liveAsst.aguiTurn)

    // 收尾保护：live 已有正文/过程层，且库没有明显更长 → 不动，避免闪没再闪回
    if (onlyIfRicher) {
      if (liveAsst && (liveLen > 0 || liveHasProcess) && histLen <= liveLen + 40) {
        return
      }
      // 库甚至还没落到最新助手行（短回复常见）→ 保留 live
      if (liveAsst && liveLen > 0 && (!histAsst || histLen === 0)) {
        return
      }
    }

    const merged = messages.map((m) => ({ ...m }))
    const lastIdx = merged.length - 1
    const canAttachLive =
      liveAsst && lastIdx >= 0 && merged[lastIdx].role === 'assistant' && !getState().streaming
    if (canAttachLive) {
      const richerText = liveLen >= histLen ? liveAsst.text : merged[lastIdx].text
      merged[lastIdx] = {
        ...merged[lastIdx],
        text: richerText,
        runId: liveAsst.runId || merged[lastIdx].runId,
        durationStr: liveAsst.durationStr || merged[lastIdx].durationStr,
        // 历史行常只有正文：把本轮 MessageRow 过程层（工具/分段/思考）留住
        tools: Array.isArray(liveAsst.tools) && liveAsst.tools.length ? liveAsst.tools : merged[lastIdx].tools,
        segments:
          Array.isArray(liveAsst.segments) && liveAsst.segments.length
            ? liveAsst.segments
            : merged[lastIdx].segments,
        reasoningPreview: liveAsst.reasoningPreview || merged[lastIdx].reasoningPreview,
        reasoningSegments: liveAsst.reasoningSegments || merged[lastIdx].reasoningSegments,
        reasoning: liveAsst.reasoning || merged[lastIdx].reasoning,
        aguiTurn: liveAsst.aguiTurn || merged[lastIdx].aguiTurn,
      }
      patchState({ messages: merged })
      return
    }
    if (liveAsst && (liveLen > histLen || liveHasProcess) && !getState().streaming) {
      // 库里已有同文助手行时勿再 push，否则语音「最近对话」会双份显示
      const histTextNorm = String(histAsst?.text || '').trim()
      const liveTextNorm = String(liveAsst.text || '').trim()
      if (histAsst && histTextNorm && liveTextNorm && histTextNorm === liveTextNorm) {
        if (onlyIfRicher) return
        patchState({ messages })
        return
      }
      merged.push({
        id: liveAsst.id || `asst-live-${Date.now()}`,
        role: 'assistant',
        text: liveAsst.text,
        kind: 'text',
        runId: liveAsst.runId,
        durationStr: liveAsst.durationStr,
        tools: liveAsst.tools,
        segments: liveAsst.segments,
        reasoningPreview: liveAsst.reasoningPreview,
        reasoningSegments: liveAsst.reasoningSegments,
        reasoning: liveAsst.reasoning,
        aguiTurn: liveAsst.aguiTurn,
      })
      patchState({ messages: merged })
      return
    }
    if (onlyIfRicher) return
    patchState({ messages })
  } catch {
    /* keep memory mirror */
  }
}

/**
 * 页面快照指纹：同页连续发送不重复附带（保 KV cache；可损失未变化页的重复提醒）。
 * @param {Record<string, unknown> | null | undefined} snap
 */
export function fingerprintXiaomiPageSnap(snap) {
  if (!snap || typeof snap !== 'object') return ''
  const ui = snap.ui && typeof snap.ui === 'object' ? /** @type {Record<string, unknown>} */ (snap.ui) : {}
  const chat =
    (snap.chat && typeof snap.chat === 'object' ? /** @type {Record<string, unknown>} */ (snap.chat) : null) ||
    (ui.chatSession && typeof ui.chatSession === 'object'
      ? /** @type {Record<string, unknown>} */ (ui.chatSession)
      : null)
  const tabs = Array.isArray(ui.activeTabs) ? ui.activeTabs.map((t) => String(t || '')).join(',') : ''
  const selected = Array.isArray(ui.selected)
    ? ui.selected
        .map((s) => {
          if (s && typeof s === 'object') {
            const o = /** @type {Record<string, unknown>} */ (s)
            return `${o.id || ''}:${o.label || ''}`
          }
          return String(s || '')
        })
        .join('|')
    : ''
  return [
    snap.module || '',
    snap.route || '',
    snap.contextType || '',
    snap.contextId || '',
    snap.label || '',
    ui.pageTitle || '',
    tabs,
    selected,
    chat ? `${chat.sessionKey || ''}:${chat.runState || ''}` : '',
  ].join('\n')
}

/**
 * 切路由时只刷新本地感知即可；真正注入在 send 且指纹变化时。
 * @param {Partial<{ label?: string, contextLabel?: string, contextId?: string, contextType?: string, route?: string, module?: string }>} [override]
 * @returns {Promise<Record<string, unknown> | null>}
 */
export async function syncXiaomiPageContext(override = {}) {
  return collectXiaomiPageSnapshot(undefined, override)
}

/**
 * Send user text to backend xiaomi agent.
 * 页面快照：指纹变化才写入 runContext → 后端 ephemeral Human（name=xiaomi_ui_context），不进气泡、不进 system。
 * @param {string} text
 * @param {{ label?: string, contextLabel?: string, contextId?: string, contextType?: string, route?: string, module?: string, voiceInitiated?: boolean }} [ctx]
 */
export async function sendXiaomiChat(text, ctx = {}) {
  const raw = String(text || '').trim()
  if (!raw) return
  // 语音近义去重：Frame 已发「看一下…发送两次」，continuous 再塞「…发送了两次」不应打断重发。
  // 戳必须在任何 await 前落下，否则两路并发会一起穿过。
  if (ctx.voiceInitiated) {
    const now = Date.now()
    if (
      _lastVoiceSendNorm &&
      now - _lastVoiceSendAtMs < VOICE_SEND_DEDUPE_MS &&
      _isNearDuplicateVoiceText(raw, _lastVoiceSendNorm)
    ) {
      try {
        const { voiceFeLog } = await import('../../lib/xiaomi-voice/voice-file-log.js')
        voiceFeLog(
          '对话',
          `语音近义去重 → 丢弃重复发问：「${raw.slice(0, 80)}」（距上次 ${now - _lastVoiceSendAtMs}ms）`,
        )
      } catch {
        /* ignore */
      }
      return
    }
    _lastVoiceSendNorm = _normalizeVoiceSendText(raw)
    _lastVoiceSendAtMs = now
  }
  // 语音多轮：近义/延长句上面已丢；只有「明显新一句」才 barge abort。
  // 文本路径仍拒绝并发。
  if (getState().streaming) {
    if (ctx.voiceInitiated) {
      try {
        const { voiceFeLog } = await import('../../lib/xiaomi-voice/voice-file-log.js')
        voiceFeLog('对话', `上一轮仍在生成 → 语音打断后重发：「${raw.slice(0, 80)}」`)
      } catch {
        /* ignore */
      }
      await stopXiaomiChat()
      await new Promise((r) => setTimeout(r, 60))
    } else {
      throw new Error('正在生成中，请先停止')
    }
  }

  const t0 = Date.now()
  const voiceHot = !!ctx.voiceInitiated
  const mark = (step) => {
    if (!voiceHot) return
    try {
      _voiceChatLog('时效', `sendXiaomiChat ${step} +${Date.now() - t0}ms`)
    } catch {
      /* ignore */
    }
  }

  // 已有会话则不要先 chatHistory：否则每条消息都多一轮往返，且会冲掉乐观气泡。
  const hadSession = !!String(getState().sessionKey || readStoredSessionKey() || '').trim()
  const key = await ensureXiaomiSession({ reloadHistory: !hadSession })
  mark(`ensureSession had=${hadSession ? 1 : 0}`)
  bindXiaomiStreamListener()
  _sealedRunId = ''
  _activeRunId = ''

  const speak = await xiaomiShouldSpeak()
  void import('../../lib/xiaomi-voice-defaults.js').then(({ xiaomiVoiceLog }) =>
    xiaomiVoiceLog(
      'sendXiaomiChat',
      { voiceInitiated: voiceHot, speak, textLen: raw.length },
      JSON.stringify(raw.slice(0, 40)),
    ),
  )
  try {
    const { noteVoicePanelSend } = await import('../../lib/xiaomi-voice/voice-file-log.js')
    noteVoicePanelSend(raw, {
      source: voiceHot ? '语音发问' : '文本发问',
      detail: `voice=${voiceHot} len=${raw.length}`,
    })
  } catch {
    /* ignore */
  }
  if (speak) {
    await armXiaomiVoiceReply({ voiceInitiated: voiceHot })
    mark('armVoice')
  } else {
    clearXiaomiVoiceReply()
  }

  const live = extractPageContext()
  /** @type {Record<string, string>} */
  const merged = { ...live }
  for (const [k, v] of Object.entries(ctx)) {
    if (k === 'voiceInitiated' || k === 'onSubmitted' || k === 'attachments') continue
    const s = v == null ? '' : String(v).trim()
    if (s) merged[k] = s
  }
  const pageSnap = collectXiaomiPageSnapshot(undefined, merged)
  const fp = fingerprintXiaomiPageSnap(pageSnap)
  let prevFp = ''
  try {
    prevFp = String(wsClient.getSessionContext(key)?.xiaomi_page_context_fp || '').trim()
  } catch {
    prevFp = ''
  }
  const pageChanged = !prevFp || fp !== prevFp

  // 语音热路径：页面上下文同步不可挡 chatSend（日志曾卡 chatUpdateContext ~6s）
  const ctxPayload = {
    agent_name: XIAOMI_AGENT,
    agent_id: XIAOMI_AGENT,
    xiaomi_global_assistant: true,
    ...XIAOMI_THINKING_OFF,
    xiaomi_page_context: pageChanged ? pageSnap : null,
    xiaomi_page_context_fp: fp || null,
  }
  // 先写本地 session map：chatSend 读 getSessionContext；仅走 api.chatUpdateContext
  // 时本地 map 可能仍缺 agent/关思考，语音身份识别会漏、思考硬闸也会晚一拍。
  try {
    await wsClient.updateSessionContext(key, {
      agent_name: XIAOMI_AGENT,
      agent_id: XIAOMI_AGENT,
      xiaomi_global_assistant: true,
      ...XIAOMI_THINKING_OFF,
    }, { localOnly: true })
  } catch {
    /* ignore */
  }
  if (voiceHot) {
    void api.chatUpdateContext(key, ctxPayload).catch((e) => {
      console.warn('[xiaomi] page context sync failed (bg)', e)
    })
    mark(`contextSync bg pageChanged=${pageChanged ? 1 : 0}`)
  } else {
    try {
      await api.chatUpdateContext(key, ctxPayload)
    } catch (e) {
      console.warn('[xiaomi] page context sync failed', e)
    }
  }

  const userMsgId = `user-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  _runStartedAtMs = Date.now()
  const messages = [
    ...(getState().messages || []),
    {
      id: userMsgId,
      role: 'user',
      text: raw,
      kind: 'text',
      createdAt: new Date().toISOString(),
    },
    {
      id: `asst-pending-${Date.now()}`,
      role: 'assistant',
      text: '',
      kind: 'text',
      pending: true,
      streaming: true,
    },
  ]
  patchState({ messages, streaming: true, draft: '', activeView: 'chat' }, { persistUi: true })
  _voiceChatLog(
    '对话',
    `chatSend 准备 session=${key.slice(0, 12)}… agent=${XIAOMI_AGENT} voice=${voiceHot} prep=+${Date.now() - t0}ms`,
    raw.slice(0, 80),
  )
  // 语音：prep 完即可释放 Frame `_sending`，勿等整轮 stream 结束（曾卡 13s+）
  try {
    if (typeof ctx.onSubmitted === 'function') ctx.onSubmitted({ messageId: userMsgId })
  } catch {
    /* ignore */
  }

  try {
    const voiceReply = speak
    const attachments = Array.isArray(ctx.attachments) ? ctx.attachments : []
    await wsClient.chatSend(key, raw, attachments, [], {
      messageId: userMsgId,
      // 不依赖 sessionContext 竞态：每条小V 发送都钉死前台身份 + 关思考
      forceXiaomiFrontDesk: true,
      ...(voiceHot ? { voiceInitiated: true } : {}),
      ...(voiceReply ? { voiceReply: true } : {}),
    })
    _voiceChatLog(
      '对话',
      `chatSend 已提交 messageId=${userMsgId} voiceReply=${!!voiceReply} total=+${Date.now() - t0}ms`,
    )
    // chatSend 后 thread 通常已落库：立刻 resolve + warm，缩短 V4 空白窗
    void bindXiaomiV4Thread(key)
  } catch (e) {
    clearXiaomiVoiceReply()
    _runStartedAtMs = 0
    const err = String(e?.message || e || '发送失败')
    _voiceChatLog('错误', `chatSend 失败：${err.slice(0, 200)}`)
    const cur = [...(getState().messages || [])]
    const last = cur[cur.length - 1]
    if (last?.pending) cur.pop()
    patchState({
      streaming: false,
      messages: [...cur, { id: `err-${Date.now()}`, role: 'system', text: err, kind: 'error' }],
    })
    throw e
  }
}

export async function stopXiaomiChat() {
  const key = String(getState().sessionKey || '').trim()
  if (!key) return
  const runId = _activeRunId || wsClient.getCollabChatRunId?.(key) || ''
  try {
    if (runId) await api.chatAbort?.(key, runId, { userInitiated: true })
    else await api.chatSessionsStopExecution?.(key).catch(() => {})
  } catch {
    try {
      wsClient.abortStreamWire?.(key, runId)
    } catch {
      /* ignore */
    }
  }
  // 标记已封存，避免 abort 后迟到帧再次 streaming:true
  if (runId) _sealedRunId = String(runId)
  _activeRunId = ''
  _aguiTurn = null
  _runStartedAtMs = 0
  const messages = [...(getState().messages || [])]
  const last = messages[messages.length - 1]
  if (last && last.role === 'assistant' && (last.streaming || last.pending)) {
    last.streaming = false
    last.pending = false
    messages[messages.length - 1] = { ...last }
  }
  patchState({ messages, streaming: false })
}

/**
 * 在当前小V会话内开新轮次：清空 transcript，换新 LangGraph thread（session_key 不变）。
 * 对齐智能体员工「每轮新 thread」的隔离感，避免一直叠在超长历史上。
 * @returns {Promise<string>} sessionKey
 */
export async function startXiaomiNewRound() {
  if (getState().streaming) {
    await stopXiaomiChat().catch(() => {})
  }
  // 本函数随后会 reset 并清空 UI，不必先拉旧历史
  const key = await ensureXiaomiSession({ reloadHistory: false })
  await api.chatSessionsReset(key)
  await api
    .chatUpdateContext(key, {
      agent_name: XIAOMI_AGENT,
      agent_id: XIAOMI_AGENT,
      xiaomi_global_assistant: true,
      ...XIAOMI_THINKING_OFF,
      xiaomi_page_context: null,
      xiaomi_page_context_fp: null,
    })
    .catch(() => {})
  _activeRunId = ''
  _aguiTurn = null
  _runStartedAtMs = 0
  clearXiaomiVoiceReply()
  patchState(
    {
      messages: [
        {
          id: `sys-round-${Date.now()}`,
          role: 'system',
          kind: 'text',
          text: '已新开一轮：此前对话上下文已清空，可以重新提问。',
        },
      ],
      streaming: false,
      activeView: 'chat',
      sessionHistoryOpen: false,
    },
    { persistUi: true },
  )
  return key
}

function isXiaomiSessionRow(row) {
  if (!row || typeof row !== 'object') return false
  const ctx = row.context && typeof row.context === 'object' ? row.context : {}
  if (ctx.xiaomi_global_assistant === true || ctx.xiaomi_global_assistant === 'true') return true
  const aid = String(row.agentId || row.agent_id || ctx.agent_id || ctx.agent_name || '')
    .trim()
    .toLowerCase()
  if (aid === XIAOMI_AGENT) return true
  const sk = String(row.sessionKey || row.key || '').toLowerCase()
  if (sk.includes('xiaomi')) return true
  const title = String(row.title || '')
  if (title.includes('小V')) return true
  return false
}

function normalizeXiaomiSessionRow(row) {
  const key = String(row?.sessionKey || row?.key || '').trim()
  return {
    key,
    title: String(row?.title || '').trim() || XIAOMI_SESSION_TITLE,
    updatedAt: Number(row?.updatedAt || row?.updated_at || 0) || 0,
    messageCount: Number(row?.messageCount || row?.message_count || 0) || 0,
  }
}

/** 拉取小V 历史会话列表（写入 store.xiaomiSessions） */
export async function refreshXiaomiSessionList() {
  patchState({ xiaomiSessionsLoading: true })
  try {
    const res = await api.chatSessionsList(100, 0)
    const all = Array.isArray(res?.sessions) ? res.sessions : Array.isArray(res) ? res : []
    const mine = all.filter(isXiaomiSessionRow).map(normalizeXiaomiSessionRow).filter((s) => s.key)
    // 当前会话即使列表暂未返回也补上
    const cur = String(getState().sessionKey || '').trim()
    if (cur && !mine.some((s) => s.key === cur)) {
      mine.unshift({
        key: cur,
        title: XIAOMI_SESSION_TITLE,
        updatedAt: Date.now(),
        messageCount: (getState().messages || []).length,
      })
    }
    mine.sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
    patchState({ xiaomiSessions: mine, xiaomiSessionsLoading: false })
    return mine
  } catch (e) {
    patchState({ xiaomiSessionsLoading: false })
    throw e
  }
}

/**
 * 切换到已有小V 会话并加载历史。
 * @param {string} sessionKey
 */
export async function switchXiaomiSession(sessionKey) {
  const key = String(sessionKey || '').trim()
  if (!key) throw new Error('会话无效')
  if (getState().streaming) {
    await stopXiaomiChat().catch(() => {})
  }
  _activeRunId = ''
  _sealedRunId = ''
  _aguiTurn = null
  _runStartedAtMs = 0
  clearXiaomiVoiceReply()
  writeStoredSessionKey(key)
  patchState(
    {
      sessionKey: key,
      messages: [],
      streaming: false,
      activeView: 'chat',
      selectedContact: 'xiaomi',
      sessionHistoryOpen: false,
      loading: true,
    },
    { persistUi: true },
  )
  try {
    await api
      .chatUpdateContext(key, {
        agent_name: XIAOMI_AGENT,
        agent_id: XIAOMI_AGENT,
        use_claude_code_chat: false,
        xiaomi_global_assistant: true,
        ...XIAOMI_THINKING_OFF,
      })
      .catch(() => {})
    const hist = await api.chatHistory(key, 80).catch(() => ({ messages: [] }))
    const messages = historyToUiMessages(hist?.messages || [])
    patchState({ messages, loading: false })
    bindXiaomiStreamListener()
    void bindXiaomiV4Thread(key)
  } catch (e) {
    patchState({ loading: false, error: String(e?.message || e || '加载会话失败') })
    throw e
  }
  return key
}

/**
 * 新开一个小V 对话会话（新 session_key，不复用旧线程）。
 * @returns {Promise<string>}
 */
export async function startXiaomiNewChat() {
  if (getState().streaming) {
    await stopXiaomiChat().catch(() => {})
  }
  _activeRunId = ''
  _aguiTurn = null
  _runStartedAtMs = 0
  clearXiaomiVoiceReply()
  const row = await api.chatSessionsCreate(XIAOMI_AGENT, {
    title: XIAOMI_SESSION_TITLE,
    ensureThread: false,
    context: {
      agent_name: XIAOMI_AGENT,
      agent_id: XIAOMI_AGENT,
      xiaomi_global_assistant: true,
      memory_enabled: true,
      ...XIAOMI_THINKING_OFF,
    },
  })
  const key = String(row?.sessionKey || row?.key || '').trim()
  if (!key) throw new Error('创建小V会话失败')
  writeStoredSessionKey(key)
  patchState(
    {
      sessionKey: key,
      messages: [],
      streaming: false,
      activeView: 'chat',
      selectedContact: 'xiaomi',
      sessionHistoryOpen: false,
      draft: '',
    },
    { persistUi: true },
  )
  bindXiaomiStreamListener()
  void refreshXiaomiSessionList().catch(() => {})
  return key
}
