/**
 * 部门群聊：侧栏时间线 + @ 点名（员工 sticky 全工具会话 / 多轮衔接）+ 定稿落盘 + 嵌套 @ 自动接力。
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react'
import { Check, Copy, Loader2, Pencil, Send, Square, Volume2, VolumeX, X } from 'lucide-react'
import { api, getGatewayBaseUrl, gatewayProxy } from '../../lib/tauri-api.js'
import {
  ensureMeReady,
  getCachedMe,
  sessionLabel,
  userAvatarUrl,
} from '../../lib/account-session.js'
import { toast } from '../../components/toast.js'
import {
  deptMemberWorkSessionKey,
  ensureDeptMemberWorkSessionKey,
  loadLatestDeptMemberReply,
  runDeptMemberWorkTurn,
} from '../lib/dept-member-work-session.js'
import { deptChatSessionKey } from '../lib/dept-chat-session.js'
import {
  isDeptGroupStewardCode,
  resolveDeptGroupWakeTargets,
  withDeptGroupSteward,
} from '../lib/dept-group-steward.js'
import {
  loadDeptGroupWakePrefs,
  saveDeptGroupWakePrefs,
  subscribeDeptGroupWakePrefs,
  type DeptGroupWakePrefs,
} from '../lib/dept-group-prefs.js'
import {
  extractMentionGoal,
  findMentionSpans,
  hasUnresolvedAtMentions,
  parseMentions,
  stripLeadingMentions,
} from '../lib/dept-group-mentions.js'
import {
  DeptGroupWakeQueue,
  collapseWakeJobsForRail,
  isWakeBusyError,
  type WakeJobSnapshot,
} from '../lib/dept-group-wake-queue.js'
import {
  diffWakeJobTransitions,
  loadDeptGroupAuditTrail,
  persistDeptGroupWakeEvent,
  wakeEventsToJobSnapshots,
} from '../lib/dept-group-audit.js'
import {
  deptGroupWakeChainKey,
  canNestFurther,
  headCatcherNestDepth,
  shouldAutoNestWake,
} from '../lib/dept-group-nest-policy.js'
// 叫醒队列旁路持久化：审计 + 打断落终态；冷启动只作废残留，不自动续跑。
// 旁路=失败静默，编排语义仍在前端 DeptGroupWakeQueue 内。
import { DeptGroupWakePersist } from '../lib/dept-group-wake-persist.js'
import {
  mergeWakeJobSnapshots,
  resolveMentionDispatchStatus,
  wakeStatusLabel,
} from '../lib/dept-group-dispatch-status.js'
import {
  clearDeptGroupLiveMap,
  DEPT_GROUP_INSERT_MENTION_EVENT,
  deptMemberLiveLabel,
  getDeptMemberLivePhase,
  setDeptGroupLiveActivity,
  setDeptGroupLiveMap,
  type DeptGroupInsertMentionDetail,
  type DeptGroupLiveActivityMap,
  type DeptGroupLiveMap,
} from '../lib/dept-group-live.js'
import { logDeptGroupWake } from '../lib/dept-group-wake-log.js'
import {
  dedupeMirroredReplies,
  finalizeDeptGroupMessage,
  loadDeptGroupMessages,
  migrateLocalDeptChatIfNeeded,
  readLocalDeptChatBackup,
  upsertDeptGroupMessage,
  workSessionKeyForSpeaker,
  type DeptGroupAttachment,
  type DeptGroupTimelineMsg,
} from '../lib/dept-group-transcript.js'
// 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
// 群近期上下文改按 token 预算裁剪（用户拍板：不按天翻篇，也不该按条数硬编码）
import { buildRecentGroupContext } from '../lib/dept-group-context.js'
import {
  isPersonOnDuty,
  personDutyLabel,
  type HomeCmdDept,
  type HomeCmdPerson,
} from './HomeOrgCommandBoard.js'
import { EmployeeStageAvatar } from './EmployeeStageAvatar.js'
import { DeptAvatar } from './DeptAvatar.js'
import { showEditDeptModal } from '../../lib/proactive-dept-edit.js'
import {
  enableDeptGroupTtsFromUserGesture,
  isDeptGroupTtsMuted,
  markDeptGroupTtsBaseline,
  pauseDeptGroupTts,
  stopDeptGroupTts,
  subscribeDeptGroupTtsUtterance,
  syncDeptGroupTts,
  toggleDeptGroupTtsMuted,
} from '../lib/dept-group-tts.js'
import { DEPT_GROUP_TTS_AGENTS_CHANGED } from '../lib/dept-group-tts-agents.js'

export type GroupChatMsg = {
  id: string
  kind: 'user' | 'agent' | 'system'
  agentCode?: string
  agentName?: string
  text: string
  ts: number
  mentions?: string[]
  streaming?: boolean
  /** 正在回复时一行实时态（排队 / 当前工具） */
  liveTool?: string
  /** 由谁在群里 @ 过来的（嵌套接力） */
  fromAgentName?: string
  error?: boolean
  workSessionKey?: string
  wakeJobId?: string
  /** channels.send_message 等投到群的附件 */
  attachments?: DeptGroupAttachment[]
}

function oneLineLiveTool(raw: string | undefined, max = 72): string {
  const t = String(raw || '')
    .replace(/\s+/g, ' ')
    .trim()
  if (!t) return ''
  // 排队态只挂摘要轨，不进气泡
  if (/^排队/.test(t)) return ''
  return t.length > max ? `${t.slice(0, max)}…` : t
}

/** 流式正文过长时只留最新一段，前面用 … */
function streamingTextPreview(raw: string | undefined, max = 320): string {
  const t = String(raw || '')
    .replace(/\r\n/g, '\n')
    .trim()
  if (!t) return ''
  if (t.length <= max) return t
  const tail = t.slice(-max)
  const cut = tail.indexOf('\n')
  const body = cut >= 0 && cut < 48 ? tail.slice(cut + 1) : tail
  return `…${body}`
}

function streamingBubbleContent(msg: {
  text?: string
  liveTool?: string
}): { kind: 'text' | 'tool' | 'pending'; text: string } {
  const body = streamingTextPreview(msg.text)
  if (body) return { kind: 'text', text: body }
  const tool = oneLineLiveTool(msg.liveTool)
  if (tool && !/^回复中/.test(tool) && !/^正在输出/.test(tool)) {
    return { kind: 'tool', text: tool }
  }
  // 气泡内只留一处弱提示；名字旁 / 实时行不再叠「回复中」
  return { kind: 'pending', text: '…' }
}

/** 仅真实工具活动才挂气泡下实时行；避免与正文/右栏再叠「回复中」 */
function streamingToolLiveLine(msg: { liveTool?: string }): string {
  const tool = oneLineLiveTool(msg.liveTool)
  if (!tool || /^回复中/.test(tool) || /^正在输出/.test(tool)) return ''
  return tool
}

/**
 * 空「回复中」占位：无正文、无真实工具行。
 * 主群顶部「本轮待回复」已标谁在回；时间线再画一条会叠两层名字，
 * 且占位 ts 早于 channels.send 正文时，会排在真发言上面（顺序错乱）。
 */
function isEmptyLivePlaceholder(msg: {
  kind?: string
  streaming?: boolean
  text?: string
  liveTool?: string
}): boolean {
  if (msg.kind !== 'agent' || !msg.streaming) return false
  if (String(msg.text || '').trim()) return false
  return !streamingToolLiveLine(msg)
}

function looksLikeAgentCode(name: string, code = ''): boolean {
  const n = String(name || '').trim()
  const c = String(code || '').trim()
  if (!n) return true
  if (c && n.toLowerCase() === c.toLowerCase()) return true
  if (/[\u4e00-\u9fff]/.test(n)) return false
  return /^[a-zA-Z0-9][a-zA-Z0-9._-]{1,63}$/.test(n)
}

function resolveMsgAgentName(
  msg: { agentCode?: string; agentName?: string },
  roster: HomeCmdPerson[],
): string {
  const code = String(msg.agentCode || '').trim()
  const raw = String(msg.agentName || '').trim()
  const fromRoster = roster.find((m) => m.agent_code === code)
  const rosterName = String(fromRoster?.role_name || '').trim()
  if (rosterName) return rosterName
  if (raw && !looksLikeAgentCode(raw, code)) return raw
  return raw || code || '成员'
}

function isImageAttachment(att: DeptGroupAttachment): boolean {
  const kind = String(att.kind || '').toLowerCase()
  if (kind === 'image') return true
  const path = String(att.path || '').toLowerCase()
  return /\.(png|jpe?g|gif|webp|bmp|svg)(\?|$)/i.test(path)
}

function openDeptGroupAttachment(
  att: DeptGroupAttachment,
  opts?: { sessionKey?: string },
) {
  const path = String(att.path || '').trim()
  if (!path) return
  const name =
    String(att.name || '').trim() || path.split(/[/\\]/).pop() || '附件'
  const sk = opts?.sessionKey
  // 远程/data 图：右栏截图预览；本地路径：与主对话同一套文件右栏
  if (/^https?:\/\//i.test(path) || path.startsWith('data:')) {
    if (isImageAttachment(att)) {
      void import('../../lib/right-stage/open-right-stage-screenshot.js')
        .then((m) => {
          m.showRightStageScreenshot(path, {
            sessionKey: sk,
            title: name,
            layout: 'wide',
          })
        })
        .catch((err) => {
          console.warn('[dept-group] open remote image failed', path, err)
          toast('无法在右侧打开该图片', 'error')
        })
      return
    }
    toast('该链接请在产物路径中打开', 'info')
    return
  }
  void import('../../lib/right-stage/open-right-stage-file.js')
    .then((m) => {
      m.showRightStageFromFileLink(
        { path, label: name },
        { sessionKey: sk, layout: 'wide' },
      )
    })
    .catch((err) => {
      console.warn('[dept-group] open attachment failed', path, err)
      toast('无法在右侧打开该文件', 'error')
    })
}

function DeptGroupAttachmentBlock({
  attachments,
  sessionKey,
}: {
  attachments?: DeptGroupAttachment[]
  sessionKey?: string
}) {
  const list = Array.isArray(attachments) ? attachments.filter((a) => a?.path) : []
  const [urls, setUrls] = useState<Record<string, string>>({})
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const base = String((await getGatewayBaseUrl()) || '').replace(/\/+$/, '')
        if (!base || cancelled) return
        const next: Record<string, string> = {}
        for (const a of list) {
          const p = String(a.path || '').trim()
          if (!p) continue
          if (/^https?:\/\//i.test(p) || p.startsWith('data:')) {
            next[p] = p
            continue
          }
          // 缩略图仍走 serve-file；点击打开右栏，不跳浏览器
          next[p] = `${base}/api/workspaces/serve-file?path=${encodeURIComponent(p)}`
        }
        if (!cancelled) setUrls(next)
      } catch {
        /* preview optional */
      }
    })()
    return () => {
      cancelled = true
    }
  }, [list.map((a) => a.path).join('|')])
  if (!list.length) return null
  return (
    <div className="dept-im__attachments">
      {list.map((a) => {
        const path = String(a.path || '').trim()
        const name = String(a.name || '').trim() || path.split(/[/\\]/).pop() || '附件'
        const src =
          urls[path] ||
          (/^https?:\/\//i.test(path) || path.startsWith('data:') ? path : '')
        if (isImageAttachment(a)) {
          return (
            <button
              key={path}
              type="button"
              className="dept-im__att-image"
              title={`在右侧查看 ${name}`}
              onClick={(e) => {
                e.preventDefault()
                e.stopPropagation()
                openDeptGroupAttachment(a, { sessionKey })
              }}
            >
              {src ? <img src={src} alt={name} loading="lazy" /> : <span>{name}</span>}
            </button>
          )
        }
        return (
          <button
            key={path}
            type="button"
            className="dept-im__att-file"
            title={`在右侧打开 ${path}`}
            onClick={(e) => {
              e.preventDefault()
              e.stopPropagation()
              openDeptGroupAttachment(a, { sessionKey })
            }}
          >
            {name}
          </button>
        )
      })}
    </div>
  )
}

function DeptGroupCopyBtn({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  const body = String(text || '').trim()
  if (!body) return null
  return (
    <button
      type="button"
      className="dept-im__copy-btn"
      title={copied ? '已复制' : '复制'}
      aria-label={copied ? '已复制' : '复制消息'}
      onClick={(e) => {
        e.preventDefault()
        e.stopPropagation()
        void (async () => {
          try {
            await navigator.clipboard.writeText(body)
            setCopied(true)
            window.setTimeout(() => setCopied(false), 1200)
          } catch {
            toast('复制失败', 'error')
          }
        })()
      }}
    >
      {copied ? <Check size={13} strokeWidth={2} aria-hidden /> : <Copy size={13} strokeWidth={2} aria-hidden />}
    </button>
  )
}

type ThreadLine = {
  id: string
  role: string
  text: string
  ts: number
}

const MAX_NEST_DEPTH = 2

function formatClock(ts: number): string {
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  const hh = `${d.getHours()}`.padStart(2, '0')
  const mm = `${d.getMinutes()}`.padStart(2, '0')
  return `${hh}:${mm}`
}

/** 派发过程提示 / 空操作说明：主区不当作消息展示 */
function isNoiseSystemMsg(msg: GroupChatMsg): boolean {
  if (msg.kind !== 'system' || msg.error) return false
  const t = msg.text || ''
  return /正在派发|已记入群记录|用 @成员名/.test(t)
}

/** 与左下角 shell-account 同源：登录用户头像 */
function SelfChatAvatar({
  me,
  gatewayBase,
  name,
}: {
  me: unknown
  gatewayBase: string
  name: string
}) {
  const url = userAvatarUrl(me, gatewayBase)
  if (url) {
    return (
      <span className="dept-im__avatar dept-im__avatar--self" title={name} aria-hidden>
        <img src={url} alt="" />
      </span>
    )
  }
  return (
    <span className="dept-im__avatar dept-im__avatar--self dept-im__avatar--self-icon" title={name} aria-hidden>
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.75">
        <path d="M20 21v-2a4 4 0 00-4-4H8a4 4 0 00-4 4v2" />
        <circle cx="12" cy="7" r="4" />
      </svg>
    </span>
  )
}

/**
 * 口播 / 旁白机器 JSON：`{"heard","say","gap","avoid"}` → 只留人话 `say`。
 * 整段或夹在正文里的对象都剥；解析失败则原样返回。
 */
export function unwrapSpokenReplyJson(raw: string): string {
  const src = String(raw || '').trim()
  if (!src || !src.includes('"say"')) return src

  const tryParse = (s: string): string | null => {
    try {
      const obj = JSON.parse(s)
      if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null
      if (typeof (obj as { say?: unknown }).say !== 'string') return null
      const keys = Object.keys(obj as object)
      const looksSpoken =
        'heard' in (obj as object) ||
        'gap' in (obj as object) ||
        'avoid' in (obj as object) ||
        keys.every((k) => k === 'say' || k === 'heard' || k === 'gap' || k === 'avoid')
      if (!looksSpoken) return null
      return String((obj as { say: string }).say || '').trim()
    } catch {
      return null
    }
  }

  const whole = tryParse(src)
  if (whole !== null) return whole

  // 正文里夹一段 JSON 对象时，用匹配到的对象替换（常见：前后还有说明句）
  const re = /\{[^{}]*"say"\s*:\s*"(?:\\.|[^"\\])*"[\s\S]*?\}/g
  let hit = false
  const replaced = src.replace(re, (chunk) => {
    const say = tryParse(chunk)
    if (say === null) return chunk
    hit = true
    return say
  })
  return hit ? replaced.trim() : src
}

/**
 * 剥模型误写进正文的工具壳（``<platform>…</platform>`` / ``<bash>`` / ``<read>`` 等）。
 * 含常见笔误 ``<platform">``：标签名后多一个引号。
 * 群聊只给人看口播，这些壳在 1:1 里走工具卡，不能原样露在气泡里。
 */
export function stripInlineToolXml(raw: string): string {
  let t = String(raw || '')
  if (!t) return t
  const names = [
    'platform',
    'platform_tool',
    'bash',
    'read',
    'write',
    'edit',
    'search',
    'grep',
    'browser',
    'str_replace',
    'apply_patch',
  ]
  for (const name of names) {
    // <name …>…</name> 或 <name">…</name>
    t = t.replace(new RegExp(`<${name}[^>]*>[\\s\\S]*?<\\/${name}>`, 'gi'), '')
    // 未闭合：从开标签吃到文末（流式半截 / 漏闭标签）
    t = t.replace(new RegExp(`<${name}[^>]*>[\\s\\S]*$`, 'gi'), '')
    t = t.replace(new RegExp(`<\\/${name}>`, 'gi'), '')
  }
  // 壳内子标签偶发漏到正文外
  t = t.replace(
    /<\/?(?:action|argsjson|args_json|command|title|path|content|old_string|new_string)[^>]*>/gi,
    '',
  )
  return t.replace(/\n{3,}/g, '\n\n').trim()
}

/**
 * 群聊按微信纯文本显示：去掉工具噪音，并剥掉常见 Markdown 标记
 *（模型偶发仍输出 # / ** / 表格时，界面也不渲染成「文档腔」）。
 */
export function formatBodyText(raw: string): string {
  let t = String(raw || '')
  t = stripInlineToolXml(t)
  t = t.replace(/\[工具:[^\]]*\][^\n]*/g, '')
  t = t.replace(/^\s*（发言失败）\s*/gm, '')
  t = t.replace(/^\s*⚠️\s*/gm, '')
  // fenced code → 保留内文
  t = t.replace(/```[\w-]*\r?\n?([\s\S]*?)```/g, (_, body: string) => String(body || '').trim())
  t = t.replace(/```+/g, '')
  // 口播 JSON 放在剥 fence 之后，避免 ```json {…} ``` 漏网
  t = unwrapSpokenReplyJson(t)
  // 标题 / 引用
  t = t.replace(/^\s{0,3}#{1,6}\s+/gm, '')
  t = t.replace(/^\s{0,3}>\s?/gm, '')
  // 表格行：去掉管道，压成空格句
  t = t.replace(/^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/gm, '')
  t = t.replace(/^\s*\|(.+)\|\s*$/gm, (_, cells: string) =>
    String(cells || '')
      .split('|')
      .map((c) => c.trim())
      .filter(Boolean)
      .join('  '),
  )
  // 粗体 / 斜体 / 行内代码（保留文字；不用 lookbehind，兼容旧引擎）
  t = t.replace(/\*\*([^*]+)\*\*/g, '$1')
  t = t.replace(/__([^_]+)__/g, '$1')
  t = t.replace(/\*([^*\n]+)\*/g, '$1')
  t = t.replace(/_([^_\n]+)_/g, '$1')
  t = t.replace(/`([^`]+)`/g, '$1')
  // 链接 [文](url) → 文
  t = t.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
  // 列表符号
  t = t.replace(/^\s*[-*+]\s+/gm, '')
  t = t.replace(/^\s*\d+\.\s+/gm, '')
  // 分隔线
  t = t.replace(/^\s*-{3,}\s*$/gm, '')
  t = t.replace(/^\s*\*{3,}\s*$/gm, '')
  return t.replace(/\n{3,}/g, '\n\n').trim()
}

function extractTextFromMessage(m: any): string {
  if (!m || typeof m !== 'object') return ''
  const direct = String(m.text || m.content_text || m.body || '').trim()
  if (direct) return direct
  const content = m.content
  if (typeof content === 'string') return content.trim()
  if (Array.isArray(content)) {
    return content
      .map((p) => {
        if (typeof p === 'string') return p
        if (p && typeof p === 'object') return String(p.text || p.content || '')
        return ''
      })
      .filter(Boolean)
      .join('\n')
      .trim()
  }
  if (content && typeof content === 'object') {
    return String(content.text || content.content || '').trim()
  }
  return ''
}

function escapeReg(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/**
 * 微信式 @：轻字重 + 小头像夹在 @ 与名字之间，不用重色块。
 * 形如：@〔头像〕技术总监
 */
function renderTextWithMentions(
  text: string,
  members: HomeCmdPerson[],
  className = 'dept-im__mention',
): ReactNode {
  const raw = String(text || '')
  if (!raw) return raw
  const spans = findMentionSpans(raw, members)
  if (!spans.length) return raw
  const nodes: ReactNode[] = []
  let last = 0
  let i = 0
  for (const sp of spans) {
    if (sp.start > last) nodes.push(raw.slice(last, sp.start))
    const person =
      (sp.person && members.find((m) => m.agent_code === sp.person!.agent_code)) || null
    const name = person?.role_name || sp.token.replace(/^@/, '')
    nodes.push(
      <span key={`at-${i++}`} className={className} title={person ? `@${name}` : sp.token}>
        <span className="dept-im__mention-at">@</span>
        {person ? (
          <EmployeeStageAvatar
            agentCode={person.agent_code}
            title={person.role_name}
            size={14}
            className="dept-im__mention-avatar"
          />
        ) : null}
        <span className="dept-im__mention-name">{name}</span>
      </span>,
    )
    last = sp.end
  }
  if (last < raw.length) nodes.push(raw.slice(last))
  return nodes.length ? nodes : raw
}

/** 该 @ 消息之后，时间线上是否已有此人定稿回复（重挂无队列时兜底「已回」） */
function hasLaterAgentReply(
  msgs: GroupChatMsg[],
  sourceMsgId: string | undefined,
  agentCode: string,
): boolean {
  const code = String(agentCode || '').trim()
  const sid = String(sourceMsgId || '').trim()
  if (!code || !sid || !msgs?.length) return false
  const idx = msgs.findIndex((m) => m.id === sid)
  if (idx < 0) return false
  for (let i = idx + 1; i < msgs.length; i++) {
    const m = msgs[i]
    if (m.kind !== 'agent') continue
    if (String(m.agentCode || '').trim() !== code) continue
    if (m.streaming) continue
    const body = String(m.text || '').trim()
    if (!body || /排队|正忙|重试|正在回复|未能回复/.test(body)) continue
    return true
  }
  return false
}

/** 气泡下挂派工条：谁被 @、队列态（排队/回答中/已回）；含负责人兜底 */
function MentionDispatchStrip({
  text,
  members,
  wakeJobs,
  sourceMsgId,
  msgs,
}: {
  text: string
  members: HomeCmdPerson[]
  wakeJobs: WakeJobSnapshot[]
  sourceMsgId?: string
  msgs: GroupChatMsg[]
}) {
  const hits = parseMentions(text, members)
  const sid = String(sourceMsgId || '').trim()
  const headCatchJobs = (wakeJobs || []).filter((j) => {
    if (!sid || String(j.sourceMsgId || '').trim() !== sid) return false
    if (j.headDefaultCatcher) return true
    return String(j.chainKey || '').includes('|head-catch|')
  })
  if (!hits.length && !headCatchJobs.length) return null
  return (
    <div className="dept-im__dispatch" aria-label="已点名成员">
      {hits.map((h) => {
        const goal = extractMentionGoal(text, h).replace(/\s+/g, ' ').trim()
        const preview = goal.length > 36 ? `${goal.slice(0, 36)}…` : goal
        const resolved = resolveMentionDispatchStatus({
          wakeJobs,
          agentCode: h.agent_code,
          sourceMsgId,
          hasLaterReply: hasLaterAgentReply(msgs, sourceMsgId, h.agent_code),
        })
        const st = resolved.status
        return (
          <span
            key={h.agent_code}
            className={`dept-im__dispatch-chip${st ? ` is-${st}` : resolved.miss ? ' is-miss' : ''}`}
            title={preview || undefined}
          >
            <span className="dept-im__dispatch-arrow" aria-hidden>
              →
            </span>
            <EmployeeStageAvatar agentCode={h.agent_code} title={h.role_name} size={14} />
            <span className="dept-im__dispatch-who">@{h.role_name}</span>
            <span
              className={`dept-im__dispatch-status${resolved.miss ? ' is-miss' : ''}`}
            >
              {resolved.label}
            </span>
            {preview ? <span className="dept-im__dispatch-goal">{preview}</span> : null}
          </span>
        )
      })}
      {headCatchJobs.map((j) => {
        const st = j.status
        const label = wakeStatusLabel(st) || '承接'
        const later = hasLaterAgentReply(msgs, sourceMsgId, j.agentCode)
        const show = later && st !== 'queued' && st !== 'running' ? '已回' : label
        return (
          <span
            key={`head-${j.id}`}
            className={`dept-im__dispatch-chip${st ? ` is-${st}` : ''}${
              later && st === 'done' ? ' is-done' : ''
            }`}
            title="负责人兜底承接"
          >
            <span className="dept-im__dispatch-arrow" aria-hidden>
              →
            </span>
            <EmployeeStageAvatar agentCode={j.agentCode} title={j.roleName} size={14} />
            <span className="dept-im__dispatch-who">{j.roleName}</span>
            <span className="dept-im__dispatch-status">{later ? '已回' : show}</span>
            <span className="dept-im__dispatch-goal">负责人承接</span>
          </span>
        )
      })}
    </div>
  )
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms))
}

const WEEKDAY_ZH = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六']

/** 微信居中时间：同日 HH:mm；昨日/近周带星期；更早补月日 */
function formatChatTime(ts: number): string {
  const d = new Date(Number(ts) || Date.now())
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  const clock = `${hh}:${mm}`

  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const startOfMsg = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  const dayDiff = Math.round((startOfToday - startOfMsg) / 86400000)

  if (dayDiff === 0) return clock
  if (dayDiff === 1) return `昨天 ${clock}`
  if (dayDiff > 1 && dayDiff < 7) return `${WEEKDAY_ZH[d.getDay()]} ${clock}`
  const mo = d.getMonth() + 1
  const day = d.getDate()
  if (d.getFullYear() === now.getFullYear()) return `${mo}月${day}日 ${clock}`
  return `${d.getFullYear()}年${mo}月${day}日 ${clock}`
}

/** 与上条间隔 ≥5 分钟才插居中时间（微信习惯） */
function shouldShowTimeSep(prevTs: number | null | undefined, ts: number): boolean {
  if (prevTs == null || !Number.isFinite(prevTs)) return true
  return Math.abs(Number(ts) - Number(prevTs)) >= 5 * 60 * 1000
}

export type HomeDeptGroupChatProps = {
  dept: HomeCmdDept
  onClose: () => void
  onOpenEmployeePage: (code: string) => void
  /** aside=首页指挥台侧栏；main=V4 主对话区 */
  variant?: 'aside' | 'main'
  /** 主壳 sessionKey（部门群为 dept:{id}:chat），给右栏 employeeProcess 钉作用域 */
  shellSessionKey?: string
}

export function HomeDeptGroupChat({
  dept,
  onClose,
  onOpenEmployeePage,
  variant = 'aside',
  shellSessionKey,
}: HomeDeptGroupChatProps) {
  const members = dept.members
  /** 含小V：@ 选人 / 侧栏芯片；员工表本身没有群管家 */
  const roster = useMemo(
    () => withDeptGroupSteward(members, dept.name),
    [members, dept.name],
  )
  const [msgs, setMsgs] = useState<GroupChatMsg[]>([])
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [mentionOpen, setMentionOpen] = useState(false)
  const [mentionFilter, setMentionFilter] = useState('')
  const [mentionHi, setMentionHi] = useState(0)
  const [threadCode, setThreadCode] = useState<string | null>(null)
  const [threadLines, setThreadLines] = useState<ThreadLine[]>([])
  const [threadLoading, setThreadLoading] = useState(false)
  const listRef = useRef<HTMLDivElement>(null)
  const stickBottomRef = useRef(true)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const mentionListRef = useRef<HTMLUListElement>(null)
  const membersRef = useRef(members)
  const rosterRef = useRef(roster)
  const deptNameRef = useRef(dept.name)
  const msgsRef = useRef<GroupChatMsg[]>([])
  const aliveRef = useRef(true)
  const wakeQueueRef = useRef<DeptGroupWakeQueue | null>(null)
  const persistWakeRef = useRef<DeptGroupWakePersist | null>(null)
  const bubbleByJobRef = useRef(new Map<string, string>())
  /** 正在跑的 sticky（含 :rN），打断时必须 abort 这个键，不能只打逻辑键 */
  const liveWorkSessionByAgentRef = useRef(new Map<string, string>())
  const interruptAgentRef = useRef<
    (agentCode: string, opts?: { silent?: boolean }) => Promise<void>
  >(async () => {})
  const threadReqRef = useRef(0)
  const [wakeJobs, setWakeJobs] = useState<WakeJobSnapshot[]>([])
  /** 重挂后从审计事件回灌，避免历史 @ 全显示「未入队」 */
  const [auditWakeJobs, setAuditWakeJobs] = useState<WakeJobSnapshot[]>([])
  const [wakePrefs, setWakePrefs] = useState<DeptGroupWakePrefs>(() => loadDeptGroupWakePrefs())
  const wakePrefsRef = useRef(wakePrefs)
  wakePrefsRef.current = wakePrefs
  useEffect(() => subscribeDeptGroupWakePrefs(setWakePrefs), [])
  const stripWakeJobs = useMemo(
    () => mergeWakeJobSnapshots(wakeJobs, auditWakeJobs),
    [wakeJobs, auditWakeJobs],
  )
  /** 成员资料卡：点头像弹身份信息（过程/对话/编辑收进卡内动作） */
  const [profile, setProfile] = useState<{ person: HomeCmdPerson; x: number; y: number } | null>(null)
  /** 群播报静音（localStorage）；默认开麦 */
  const [ttsMuted, setTtsMuted] = useState(() => isDeptGroupTtsMuted())
  const [ttsUtterance, setTtsUtterance] = useState<{ key: string; code: string; text: string } | null>(
    null,
  )
  /** 历史基线已打上：才允许播「之后」的新定稿 */
  const [ttsBaselineReady, setTtsBaselineReady] = useState(false)
  /** agent 配置（音色/语速）供播报泵解析 */
  const [ttsAgents, setTtsAgents] = useState<unknown[]>([])
  /** 与左下角账号芯片同源：displayName / 头像 */
  const [selfMe, setSelfMe] = useState<unknown>(() => getCachedMe())
  const [selfGatewayBase, setSelfGatewayBase] = useState('')
  const selfName = useMemo(() => {
    const label = String(sessionLabel(selfMe) || '').trim()
    if (!label || label === '同步中…' || label === '未加载') return '我'
    return label
  }, [selfMe])

  membersRef.current = members
  rosterRef.current = roster
  deptNameRef.current = dept.name
  msgsRef.current = msgs

  useEffect(() => {
    return subscribeDeptGroupTtsUtterance((u) => setTtsUtterance(u))
  }, [])

  const reloadTtsAgents = useCallback(async () => {
    try {
      const list = await api.listAgentsDetailed()
      const agents = Array.isArray(list?.agents) ? list.agents : []
      const normalized = agents.map((a: Record<string, unknown>) => ({
        ...a,
        agent_code: String(a.agent_code || a.name || '').trim(),
      }))
      setTtsAgents(normalized)
      return normalized
    } catch {
      setTtsAgents([])
      return []
    }
  }, [])

  useEffect(() => {
    void reloadTtsAgents()
  }, [dept.id, reloadTtsAgents])

  // 成员卡 / 平台改完声线 → 立刻重拉，下一句定稿用新配置
  useEffect(() => {
    const onChanged = () => {
      void reloadTtsAgents()
    }
    window.addEventListener(DEPT_GROUP_TTS_AGENTS_CHANGED, onChanged)
    const onVis = () => {
      if (!document.hidden) void reloadTtsAgents()
    }
    document.addEventListener('visibilitychange', onVis)
    // 平台工具改配置时不一定有前端事件：开麦期间轻量轮询
    const timer = window.setInterval(() => {
      if (!isDeptGroupTtsMuted()) void reloadTtsAgents()
    }, 20000)
    return () => {
      window.removeEventListener(DEPT_GROUP_TTS_AGENTS_CHANGED, onChanged)
      document.removeEventListener('visibilitychange', onVis)
      window.clearInterval(timer)
    }
  }, [reloadTtsAgents])

  useEffect(() => {
    void syncDeptGroupTts({
      deptId: dept.id,
      open: true,
      messages: msgs.map((m) => ({
        id: m.id,
        kind: m.kind,
        agentCode: m.agentCode,
        text: m.text,
        streaming: m.streaming,
        error: m.error,
        ts: m.ts,
      })),
      agents: ttsAgents as Array<{ agent_code?: string }>,
    })
  }, [dept.id, msgs, ttsAgents, ttsBaselineReady])

  useEffect(() => {
    return () => {
      // 只停播，spoken 留在 sessionStorage，避免重进同群把历史再念一遍
      pauseDeptGroupTts()
    }
  }, [dept.id])

  useEffect(() => {
    let cancelled = false
    void ensureMeReady()
      .then((me) => {
        if (!cancelled && me) setSelfMe(me)
      })
      .catch(() => {})
    void getGatewayBaseUrl()
      .then((base) => {
        if (!cancelled) setSelfGatewayBase(String(base || '').trim())
      })
      .catch(() => {})
    const onAccount = (ev: Event) => {
      const detail = (ev as CustomEvent).detail
      if (detail) setSelfMe(detail)
      else setSelfMe(getCachedMe())
    }
    window.addEventListener('evoflow:account-changed', onAccount as EventListener)
    return () => {
      cancelled = true
      window.removeEventListener('evoflow:account-changed', onAccount as EventListener)
    }
  }, [])

  const persistMsg = useCallback(
    (msg: GroupChatMsg, streamState?: 'streaming' | 'final' | 'error') => {
      const state =
        streamState ||
        (msg.error ? 'error' : msg.streaming ? 'streaming' : 'final')
      // 流式中间态只留内存；空占位 / 定稿 / 错误才写库
      if (state === 'streaming' && !msg.text) {
        void upsertDeptGroupMessage(msg as DeptGroupTimelineMsg, {
          deptId: dept.id,
          deptName: dept.name,
          streamState: 'streaming',
        }).catch((err) => {
          console.warn('[dept-group] persist streaming placeholder failed', msg.id, err)
        })
        return
      }
      if (state === 'streaming') {
        // 重挂抢救路径：允许把已有流式正文写穿，避免只剩空占位
        void upsertDeptGroupMessage(msg as DeptGroupTimelineMsg, {
          deptId: dept.id,
          deptName: dept.name,
          streamState: 'streaming',
        }).catch((err) => {
          console.warn('[dept-group] persist streaming body failed', msg.id, err)
        })
        return
      }
      void finalizeDeptGroupMessage(msg as DeptGroupTimelineMsg, {
        deptId: dept.id,
        deptName: dept.name,
      }).catch((err) => {
        console.warn('[dept-group] persist finalize failed', msg.id, err)
      })
    },
    [dept.id, dept.name],
  )
  const persistMsgRef = useRef(persistMsg)
  persistMsgRef.current = persistMsg

  useEffect(() => {
    aliveRef.current = true
    bubbleByJobRef.current = new Map()
    stickBottomRef.current = true
    setWakeJobs([])
    setAuditWakeJobs([])
    setMsgs([])
    setDraft('')
    setThreadCode(null)
    setThreadLines([])
    setTtsBaselineReady(false)
    const deptId = dept.id
    const deptName = dept.name
    // 冷启动：本地备份先上屏，别等 chatHistory / extended 路由才看到内容
    try {
      const localWarm = readLocalDeptChatBackup(deptId)
      if (localWarm.length) {
        setMsgs(dedupeMirroredReplies(localWarm) as GroupChatMsg[])
      }
    } catch {
      /* ignore */
    }
    let cancelled = false
    void migrateLocalDeptChatIfNeeded({ deptId, deptName })
      .then(async (rows) => {
        if (cancelled || !aliveRef.current) return
        // 空 streaming / 「回复未完成」：从员工 sticky 会话回填；已有正文的 streaming 残骸直接定稿
        const recovered = await Promise.all(
          (rows as GroupChatMsg[]).map(async (m) => {
            if (m.kind !== 'agent') return m
            const text = String(m.text || '').trim()
            const empty = !text || text === '（回复未完成）'
            // 重挂后库里仍标 streaming、但已有完整正文 → 清掉假「回复中」
            if (m.streaming && !empty && !/排队|正忙|重试|正在回复/.test(text)) {
              const next = { ...m, streaming: false, error: false }
              persistMsgRef.current(next)
              return next
            }
            if (!empty || !m.workSessionKey) return m
            if (!(m.streaming || m.error)) return m
            const reply = formatBodyText(await loadLatestDeptMemberReply(m.workSessionKey))
            if (!reply) return m
            const next = { ...m, text: reply, streaming: false, error: false }
            persistMsgRef.current(next)
            return next
          }),
        )
        if (cancelled || !aliveRef.current) return
        // 历史回填不整表覆盖：加载窗口内本地已 append 的气泡（用户消息/流式占位）
        // 保留在尾部，避免被更早发起的 DB 读结果抹掉、后续 delta 全部 no-op
        setMsgs((prev) => {
          if (!prev.length) return dedupeMirroredReplies(recovered as DeptGroupTimelineMsg[]) as GroupChatMsg[]
          const localIds = new Set(prev.map((m) => m.id))
          const backfill = recovered.filter((m) => !localIds.has(m.id))
          return dedupeMirroredReplies([...backfill, ...prev] as DeptGroupTimelineMsg[]) as GroupChatMsg[]
        })
        // 历史打基线：只 seed DB 回填，不要把加载窗口内新定稿的本地气泡一并标成已播
        markDeptGroupTtsBaseline(
          recovered.map((m) => ({
            id: m.id,
            kind: m.kind,
            agentCode: m.agentCode,
            text: m.text,
            streaming: m.streaming,
            error: m.error,
            ts: m.ts,
          })),
          deptId,
        )
        if (!cancelled && aliveRef.current) setTtsBaselineReady(true)
      })
      .catch(() => {
        // 历史失败也要开基线，否则永远不播新消息
        if (!cancelled && aliveRef.current) {
          markDeptGroupTtsBaseline([], deptId)
          setTtsBaselineReady(true)
        }
      })
    void loadDeptGroupAuditTrail(deptId, { limit: 200, deptName })
      .then((trail) => {
        if (cancelled || !aliveRef.current) return
        setAuditWakeJobs(wakeEventsToJobSnapshots(trail.wakeEvents || []))
      })
      .catch(() => {
        /* 无审计也不挡聊天 */
      })
    return () => {
      cancelled = true
      aliveRef.current = false
      // 叫醒队列由下方 effect 独占 dispose，这里勿再 dispose，
      // 否则 dept.name / 父级重渲染会把进行中的点名打成「已取消」。
    }
    // 只跟部门 id：name 刷新不得清空时间线 / 打断点名
  }, [dept.id])

  /* 后端 channels.send_message / 回执写入群时间线时，前端无 WS 推送 → 轻量轮询合并 */
  useEffect(() => {
    const deptId = dept.id
    const deptName = dept.name
    let cancelled = false
    const tick = async () => {
      if (cancelled || !aliveRef.current) return
      try {
        const rows = await loadDeptGroupMessages(deptId, {
          limit: 80,
          deptName,
          finalizeStale: false,
        })
        if (cancelled || !aliveRef.current || !rows.length) return
        setMsgs((prev) => {
          const byId = new Map(prev.map((m) => [m.id, m]))
          let changed = false
          const merged = [...prev]
          for (const row of rows) {
            const hit = byId.get(row.id)
            if (!hit) {
              merged.push({
                id: row.id,
                kind: row.kind,
                agentCode: row.agentCode,
                agentName: row.agentName,
                text: row.text,
                ts: row.ts,
                mentions: row.mentions,
                streaming: !!row.streaming,
                fromAgentName: row.fromAgentName,
                error: row.error,
                workSessionKey: row.workSessionKey,
                wakeJobId: row.wakeJobId,
                attachments: row.attachments,
              })
              byId.set(row.id, merged[merged.length - 1])
              changed = true
              continue
            }
            // 后端定稿附件/正文补齐（不覆盖本地仍在流式的气泡）
            if (hit.streaming) continue
            const nextAtt = row.attachments
            const attChanged =
              JSON.stringify(hit.attachments || []) !== JSON.stringify(nextAtt || [])
            const textChanged =
              !String(hit.text || '').trim() && !!String(row.text || '').trim()
            if (!attChanged && !textChanged) continue
            Object.assign(hit, {
              text: textChanged ? row.text : hit.text,
              attachments: nextAtt?.length ? nextAtt : hit.attachments,
              agentName: hit.agentName || row.agentName,
            })
            changed = true
          }
          if (changed) {
            merged.sort((a, b) => Number(a.ts || 0) - Number(b.ts || 0))
          }
          // id 合并后仍可能并存 agent-* 与 dept-reply-*/dept-send-*（镜像接管失败时）；
          // 即便本轮无新行也再跑一遍，清掉已落库的历史双份。
          const cleaned = dedupeMirroredReplies(
            (changed ? merged : prev) as DeptGroupTimelineMsg[],
          ) as GroupChatMsg[]
          if (
            cleaned.length === prev.length &&
            cleaned.every((m, i) => m.id === prev[i]?.id && m.text === prev[i]?.text)
          ) {
            return prev
          }
          return cleaned
        })
      } catch {
        /* poll best-effort */
      }
    }
    const timer = window.setInterval(() => {
      void tick()
    }, 3500)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [dept.id, dept.name])

  useEffect(() => {
    const el = listRef.current
    if (!el) return
    // 只有用户本来就在底部附近才跟随新消息；流式期间向上翻历史不被拽回
    const onScroll = () => {
      const gap = el.scrollHeight - el.scrollTop - el.clientHeight
      stickBottomRef.current = gap < 80
    }
    el.addEventListener('scroll', onScroll, { passive: true })
    return () => el.removeEventListener('scroll', onScroll)
  }, [])

  useEffect(() => {
    const el = listRef.current
    if (!el || !stickBottomRef.current) return
    el.scrollTop = el.scrollHeight
  }, [msgs])

  const threadPerson = useMemo(
    () => roster.find((m) => m.agent_code === threadCode) || null,
    [roster, threadCode],
  )

  const mentionCandidates = useMemo(() => {
    const q = mentionFilter.trim().toLowerCase()
    // 无关键字 = 全员（含小V），不必靠打字匹配才能选
    if (!q) return roster
    const filtered = roster.filter(
      (m) =>
        m.role_name.toLowerCase().includes(q) ||
        m.agent_code.toLowerCase().includes(q),
    )
    return filtered.length ? filtered : roster
  }, [roster, mentionFilter])

  useEffect(() => {
    if (!mentionOpen) return
    setMentionHi(0)
  }, [mentionOpen, mentionFilter, mentionCandidates.length])

  useEffect(() => {
    if (!mentionOpen) return
    const root = mentionListRef.current
    if (!root) return
    const el = root.querySelector<HTMLElement>('[data-mention-hi="1"]')
    el?.scrollIntoView({ block: 'nearest' })
  }, [mentionOpen, mentionHi])

  const patchMsg = useCallback(
    (id: string, patch: Partial<GroupChatMsg>) => {
      setMsgs((prev) => {
        const next = prev.map((m) => (m.id === id ? { ...m, ...patch } : m))
        const hit = next.find((m) => m.id === id)
        if (hit) {
          const becameFinal =
            (patch.streaming === false || patch.error === true) &&
            (hit.error || !hit.streaming)
          if (becameFinal) persistMsg(hit)
        }
        return next
      })
    },
    [persistMsg],
  )

  const appendMsg = useCallback(
    (msg: GroupChatMsg) => {
      setMsgs((prev) => [...prev, msg])
      persistMsg(msg)
    },
    [persistMsg],
  )

  /** 无实时流时：把完整正文打字机刷进气泡 */
  const streamBodyIntoBubble = useCallback(
    async (bubbleId: string, fullRaw: string) => {
      const full = formatBodyText(fullRaw) || '（无正文）'
      if (!aliveRef.current) return full
      const chunk = Math.max(2, Math.ceil(full.length / 48))
      for (let i = chunk; i < full.length; i += chunk) {
        if (!aliveRef.current) return full
        patchMsg(bubbleId, { text: full.slice(0, i), streaming: true })
        await sleep(28)
      }
      if (!aliveRef.current) return full
      patchMsg(bubbleId, { text: full, streaming: false, liveTool: '', error: false })
      return full
    },
    [patchMsg],
  )

  /** 主区：点成员打开 V4 右栏员工过程面板（跟岗会话 = 群 @ sticky key；不是往输入框塞 @） */
  const openEmployeeProcess = useCallback(
    (person: HomeCmdPerson | { agent_code: string; role_name?: string }) => {
      const code = String(person.agent_code || '').trim()
      if (!code) return
      const roleName =
        String((person as HomeCmdPerson).role_name || '').trim() || code
      const ownerSk =
        String(shellSessionKey || '').trim() || deptChatSessionKey(dept.id)
      const liveBusy = getDeptMemberLivePhase(dept.id, code) !== 'idle'
      setThreadCode(code)
      void (async () => {
        const ensured = await ensureDeptMemberWorkSessionKey(dept.id, code, {
          maybeRollover: false,
        })
        const employeeSk =
          ensured.sessionKey || deptMemberWorkSessionKey(dept.id, code)
        const m = await import('../../lib/right-stage/open-employee-process-stage.js')
        m.openEmployeeProcessInRightStage(
          {
            taskId: `live:${code}`,
            agentCode: code,
            roleName,
            title: roleName,
            busy: liveBusy || !!(person as HomeCmdPerson).busy,
            employeeSessionKey: employeeSk || undefined,
          },
          {
            sessionKey: ownerSk || undefined,
            layout: 'wide',
            // 用户点按钮：清收起锁，否则新会话默认折叠时签被无声创建、面板不展开
            forceExpand: true,
          },
        )
      })()
    },
    [dept.id, shellSessionKey],
  )

  /** 点头像/名字 → 资料卡；roster 里没有的（如流式新面孔）兜底合成一份 */
  const openProfile = useCallback(
    (
      person: HomeCmdPerson | { agent_code: string; role_name?: string; busy?: boolean },
      x: number,
      y: number,
    ) => {
      const code = String(person.agent_code || '').trim()
      if (!code) return
      const known = rosterRef.current.find((m) => m.agent_code === code)
      const p: HomeCmdPerson =
        known || {
          agent_code: code,
          role_name: String(person.role_name || '').trim() || code,
          department: '',
          reports_to: '',
          status: '',
          busy: !!person.busy,
          summary: '',
        }
      setProfile({ person: p, x, y })
    },
    [],
  )

  useEffect(() => {
    if (!profile) return
    const onKey = (e: Event) => {
      if ((e as globalThis.KeyboardEvent).key === 'Escape') setProfile(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [profile])

  const loadThread = useCallback(
    async (code: string) => {
      // 主对话区改走 V4 右栏，不再塞内嵌详情轨
      if (variant === 'main') {
        const person =
          rosterRef.current.find((m) => m.agent_code === code) ||
          membersRef.current.find((m) => m.agent_code === code) || {
            agent_code: code,
            role_name: code,
          }
        openEmployeeProcess(person)
        return
      }
      // 请求序号守卫：连点两人时，慢的旧响应不得覆盖新对话
      const req = ++threadReqRef.current
      setThreadCode(code)
      setThreadLoading(true)
      try {
        const ensured = await ensureDeptMemberWorkSessionKey(dept.id, code, {
          maybeRollover: false,
        })
        const sk =
          ensured.sessionKey || deptMemberWorkSessionKey(dept.id, code)
        const res = sk
          ? await api.chatHistory(sk, 60)
          : await api.proactiveGetMessages(code, { limit: 60 })
        if (req !== threadReqRef.current) return
        const rows = Array.isArray(res?.messages)
          ? res.messages
          : Array.isArray(res)
            ? res
            : []
        const lines: ThreadLine[] = rows
          .map((m: any, i: number) => {
            const text = formatBodyText(extractTextFromMessage(m))
            if (!text) return null
            const role = String(m.role || m.speaker || 'assistant').toLowerCase()
            const tsRaw = m.timestamp || m.created_at || m.ts
            const ts = typeof tsRaw === 'number' ? tsRaw : Date.parse(String(tsRaw || '')) || Date.now()
            return {
              id: String(m.id || m.message_id || `${code}-${i}-${ts}`),
              role,
              text,
              ts,
            }
          })
          .filter(Boolean) as ThreadLine[]
        setThreadLines(lines)
      } catch (e: unknown) {
        if (req !== threadReqRef.current) return
        const msg = String((e as { message?: string })?.message || e || '加载失败')
        setThreadLines([
          {
            id: `err-${Date.now()}`,
            role: 'system',
            text: `无法加载对话：${msg}`,
            ts: Date.now(),
          },
        ])
      } finally {
        if (req === threadReqRef.current) setThreadLoading(false)
      }
    },
    [dept.id, openEmployeeProcess, variant],
  )

  /**
   * 队列执行器：sticky 会话 → 流式气泡 → 嵌套 @ 入队（按人串行，多人并行）。
   */
  const runWakeJob = useCallback(
    async (input: {
      jobId: string
      attempt: number
      agentCode: string
      roleName: string
      goal: string
      depth: number
      fromAgentName?: string
      stewardMode?: boolean
      headDefaultCatcher?: boolean
      contextSummary?: string
      sourceMsgId?: string
      signal: { aborted: boolean }
    }) => {
      const person: HomeCmdPerson =
        rosterRef.current.find((m) => m.agent_code === input.agentCode) ||
        membersRef.current.find((m) => m.agent_code === input.agentCode) || {
          agent_code: input.agentCode,
          role_name: input.roleName,
          department: dept.name,
          reports_to: '',
          status: 'active',
          busy: false,
          summary: '',
        }
      const agentLc = String(person.agent_code || '').trim().toLowerCase()
      let workSessionKey = workSessionKeyForSpeaker(dept.id, person.agent_code)
      let bubbleId = bubbleByJobRef.current.get(input.jobId)
      if (!bubbleId) {
        bubbleId = `agent-${person.agent_code}-${Date.now()}`
        bubbleByJobRef.current.set(input.jobId, bubbleId)
        appendMsg({
          id: bubbleId,
          kind: 'agent',
          agentCode: person.agent_code,
          agentName: person.role_name,
          text: '',
          ts: Date.now(),
          streaming: true,
          liveTool: '回复中…',
          fromAgentName: input.fromAgentName,
          workSessionKey,
          wakeJobId: input.jobId,
        })
      } else {
        patchMsg(bubbleId, {
          text: '',
          streaming: true,
          error: false,
          liveTool: '回复中…',
          workSessionKey,
          wakeJobId: input.jobId,
        })
      }

      // 不在唤醒时自动撑开右栏「实时过程」——用户点资料卡「查看实时过程」再开。
      // 群气泡仍照常流式更新。

      try {
        let live = false
        let loggedFirstDelta = false
        let lastActLine = ''
        logDeptGroupWake({
          event: 'run_start',
          zh: `开跑 · @${person.role_name}（attempt=${input.attempt}, depth=${input.depth}）`,
          deptId: dept.id,
          deptName: dept.name,
          agentCode: person.agent_code,
          roleName: person.role_name,
          jobId: input.jobId,
          sourceMsgId: input.sourceMsgId,
          detail: {
            bubbleId,
            workSessionKey,
            attempt: input.attempt,
            depth: input.depth,
            stewardMode: !!input.stewardMode,
            headDefaultCatcher: !!input.headDefaultCatcher,
            fromAgentName: input.fromAgentName || undefined,
            goal: String(input.goal || '').slice(0, 160),
          },
        })
        const turn = await runDeptMemberWorkTurn({
          deptId: dept.id,
          deptName: dept.name,
          agentCode: person.agent_code,
          roleName: person.role_name,
          text: input.goal,
          groupContext: input.contextSummary || '',
          fromAgentName: input.fromAgentName,
          stewardMode: !!input.stewardMode,
          headDefaultCatcher: !!input.headDefaultCatcher,
          roster: input.stewardMode
            ? membersRef.current.map((m) => ({
                agent_code: m.agent_code,
                role_name: m.role_name,
              }))
            : undefined,
          signal: input.signal,
          onSessionKey: (sk) => {
            workSessionKey = sk
            if (agentLc && sk) liveWorkSessionByAgentRef.current.set(agentLc, sk)
          },
          onDelta: (t) => {
            // 即使 UI 已 aborted，仍把增量写库，避免重挂后只剩空占位
            const body = formatBodyText(t)
            if (!body) return
            live = true
            if (!loggedFirstDelta) {
              loggedFirstDelta = true
              logDeptGroupWake({
                event: 'first_delta',
                zh: `首包正文 · @${person.role_name}（${body.length}字）`,
                deptId: dept.id,
                agentCode: person.agent_code,
                roleName: person.role_name,
                jobId: input.jobId,
                detail: { bubbleId, preview: body.slice(0, 80) },
              })
            }
            if (aliveRef.current && !input.signal.aborted) {
              patchMsg(bubbleId!, { text: body, streaming: true, error: false })
            } else {
              persistMsgRef.current(
                {
                  id: bubbleId!,
                  kind: 'agent',
                  agentCode: person.agent_code,
                  agentName: person.role_name,
                  text: body,
                  ts: Date.now(),
                  streaming: true,
                  fromAgentName: input.fromAgentName,
                  workSessionKey,
                  wakeJobId: input.jobId,
                },
                'streaming',
              )
            }
          },
          onActivity: ({ text: toolLine }) => {
            const line = oneLineLiveTool(toolLine)
            if (!line || !aliveRef.current || input.signal.aborted) return
            patchMsg(bubbleId!, { liveTool: line, streaming: true, error: false })
            if (line !== lastActLine) {
              lastActLine = line
              logDeptGroupWake({
                event: 'activity',
                zh: `工具中 · @${person.role_name} · ${line}`,
                deptId: dept.id,
                agentCode: person.agent_code,
                roleName: person.role_name,
                jobId: input.jobId,
                detail: { bubbleId, tool: line },
              })
            }
          },
        })
        const reply = formatBodyText(turn.text)
        // 组件重挂 / 队列 dispose：有正文就定稿落盘，不要吞成「已取消」
        if (!aliveRef.current || input.signal.aborted) {
          if (reply) {
            persistMsgRef.current({
              id: bubbleId!,
              kind: 'agent',
              agentCode: person.agent_code,
              agentName: person.role_name,
              text: reply,
              ts: Date.now(),
              streaming: false,
              fromAgentName: input.fromAgentName,
              workSessionKey,
              wakeJobId: input.jobId,
            })
            if (aliveRef.current) {
              patchMsg(bubbleId, { text: reply, streaming: false, error: false })
            }
          } else {
            logDeptGroupWake({
              event: 'run_empty',
              level: 'warn',
              zh: `中断且无正文 · @${person.role_name}`,
              deptId: dept.id,
              agentCode: person.agent_code,
              roleName: person.role_name,
              jobId: input.jobId,
              detail: {
                bubbleId,
                aborted: !!input.signal.aborted,
                alive: !!aliveRef.current,
              },
            })
            if (aliveRef.current && input.signal.aborted) {
              // 没写出正文就别留「已打断」空气泡
              setMsgs((prev) => prev.filter((m) => m.id !== bubbleId))
              bubbleByJobRef.current.delete(input.jobId)
            }
          }
          return {}
        }
        if (!reply) {
          logDeptGroupWake({
            event: 'run_empty',
            level: 'warn',
            zh: `空回复 · @${person.role_name}（chatSend 结束无正文）`,
            deptId: dept.id,
            agentCode: person.agent_code,
            roleName: person.role_name,
            jobId: input.jobId,
            sourceMsgId: input.sourceMsgId,
            detail: { bubbleId, workSessionKey },
          })
          patchMsg(bubbleId, {
            text: '（对方没有返回正文）',
            streaming: false,
            liveTool: '',
            error: true,
          })
          return { error: '空回复' }
        }
        logDeptGroupWake({
          event: 'run_done',
          zh: `定稿 · @${person.role_name}（${reply.length}字, handoffs=${
            (turn.handoffs || []).length
          }）`,
          deptId: dept.id,
          agentCode: person.agent_code,
          roleName: person.role_name,
          jobId: input.jobId,
          sourceMsgId: input.sourceMsgId,
          detail: {
            bubbleId,
            chars: reply.length,
            liveStreamed: live,
            handoffs: (turn.handoffs || []).map((h) => h.agentCode).slice(0, 12),
            preview: reply.slice(0, 100),
          },
        })
        const finalText = live
          ? (patchMsg(bubbleId, { text: reply, streaming: false, liveTool: '', error: false }),
            reply)
          : await streamBodyIntoBubble(bubbleId, reply)

        // 嵌套接力只叫醒部门员工，避免 @小V 自循环。
        // 勿因「本轮目标是寒暄」整段 return：负责人被叫醒后 @ 下属做观众口播必须能入队
        // （逐条用 shouldAutoNestWake / isTrivialGroupNestGoal 判断子目标即可）。
        const prefs = wakePrefsRef.current
        const nestRoster = membersRef.current.filter(
          (m) => !isDeptGroupStewardCode(m.agent_code),
        )
        const headCode = String(dept.head_agent_code || '').trim()
        const speakerIsHead =
          !!headCode &&
          String(person.agent_code || '')
            .trim()
            .toLowerCase() === headCode.toLowerCase()
        // depth 触顶：挡住成员再 @ 专人，但**不能**提前 return——否则交活未 @ 时
        // 负责人兜底永远进不来（分镜师 depth=2 要导演拍板就会哑火）。
        const canNest = canNestFurther({
          fromDepth: input.depth,
          maxDepth: MAX_NEST_DEPTH,
          speakerIsHead,
        })
        const nestedFromAt = parseMentions(finalText, nestRoster).filter(
          (x) => x.agent_code !== person.agent_code && !isDeptGroupStewardCode(x.agent_code),
        )
        // 写了 @某人但花名册没对上（如 @分镜师 vs 漫剧分镜师）→ 明示，避免「上边没人待回复」 silently
        if (
          nestedFromAt.length === 0 &&
          hasUnresolvedAtMentions(finalText, nestRoster)
        ) {
          appendMsg({
            id: `sys-unresolved-at-${person.agent_code}-${Date.now()}`,
            kind: 'system',
            text: `${person.role_name} 的 @ 未能匹配本群成员（请用花名册全称或唯一简称）`,
            ts: Date.now(),
          })
        }
        if (!canNest && nestedFromAt.length > 0) {
          appendMsg({
            id: `sys-nest-depth-${person.agent_code}-${Date.now()}`,
            kind: 'system',
            text: `${person.role_name} 的 @ 未入队（嵌套过深）；请负责人在群里再 @ 一次专人`,
            ts: Date.now(),
          })
        }
        const woken = new Set<string>()
        const nested: Array<{ person: HomeCmdPerson; goal: string }> = []
        if (canNest) {
          for (const next of nestedFromAt) {
            const goal =
              extractMentionGoal(finalText, next) ||
              `「${person.role_name}」在群里 @ 了你，请直接在群里回复。`
            // 成员互相「你也打个招呼」不再自动叫醒；对观众口播/带队发言放行（见 nest-policy）
            if (!shouldAutoNestWake({ fromDepth: input.depth, goal })) continue
            woken.add(next.agent_code)
            nested.push({ person: next, goal })
          }
          for (const h of turn.handoffs || []) {
            if (!h.agentCode || h.agentCode === person.agent_code || woken.has(h.agentCode)) {
              continue
            }
            if (isDeptGroupStewardCode(h.agentCode)) continue
            const next = nestRoster.find((m) => m.agent_code === h.agentCode)
            if (!next) continue
            const goal =
              String(h.content || '').trim() ||
              `「${person.role_name}」经任务流转派给你，请在群里接手并回复。`
            if (!shouldAutoNestWake({ fromDepth: input.depth, goal })) continue
            woken.add(h.agentCode)
            nested.push({ person: next, goal })
            if (!new RegExp(`@${escapeReg(next.role_name)}`, 'i').test(finalText)) {
              appendMsg({
                id: `sys-handoff-${next.agent_code}-${Date.now()}`,
                kind: 'system',
                text: `${person.role_name} 已流转给 @${next.role_name}${
                  h.content ? `：${h.content.slice(0, 120)}` : ''
                }`,
                ts: Date.now(),
                mentions: [next.agent_code],
              })
            }
          }
        }
        // 员工未 @、也没有流转目标：负责人兜底（由「员工说话也接」开关控制）。
        // 用户发消息未 @ 始终给负责人，不走这里。
        // 负责人自己说完不再套娃；已有 @/handoff 目标时不抢戏。
        // 触顶时仍要兜底——否则「交活要拍板」会落在时间线无人接。
        let headCatcher = false
        if (
          prefs.autoHeadCatch &&
          !speakerIsHead &&
          headCode &&
          nested.length === 0
        ) {
          const head = nestRoster.find(
            (m) =>
              String(m.agent_code || '')
                .trim()
                .toLowerCase() === headCode.toLowerCase(),
          )
          if (head && !woken.has(head.agent_code)) {
            const goal =
              `「${person.role_name}」在群里发了话但没有 @ 任何人；` +
              `你是本部门负责人，请接住并回复，或再 @ 专人安排。\n\n` +
              `对方说：${finalText.slice(0, 400)}`
            if (shouldAutoNestWake({ fromDepth: input.depth, goal })) {
              woken.add(head.agent_code)
              nested.push({ person: head, goal })
              headCatcher = true
              const headBusy = (wakeQueueRef.current?.snapshot() || []).some(
                (j) =>
                  String(j.agentCode || '').trim().toLowerCase() ===
                    head.agent_code.toLowerCase() &&
                  (j.status === 'queued' || j.status === 'running'),
              )
              appendMsg({
                id: `sys-head-catch-${head.agent_code}-${Date.now()}`,
                kind: 'system',
                text: headBusy
                  ? `${person.role_name} 未点名 · 负责人 ${head.role_name} 正忙，已换题接住`
                  : `${person.role_name} 未点名 · 负责人 ${head.role_name} 承接`,
                ts: Date.now(),
                mentions: [head.agent_code],
              })
            }
          }
        }
        const q = wakeQueueRef.current
        if (!q || !nested.length) return {}
        const ctx = `【${person.role_name}】：${finalText.slice(0, 400)}`
        // 同一轮用户消息下，每人最多叫醒一次（root|->code），防相互 @ 死循环
        // chain 用本轮用户根消息防环；sourceMsgId 用当前气泡——派工条挂在谁说的 @ 上就对谁
        const rootId = String(input.sourceMsgId || bubbleId || '').trim()
        const mentionMsgId = String(bubbleId || rootId).trim()
        // 负责人兜底不占满 depth：最多落到 MAX-1，否则兜底层再 @ 专人会被触顶丢掉
        const headCatchDepth = headCatcherNestDepth(input.depth, MAX_NEST_DEPTH)
        // 只入队、不 await：否则父任务会一直 running，名单上「回复中」卡到所有下级说完
        for (const item of nested) {
          const isHeadCatch =
            headCatcher &&
            String(item.person.agent_code || '')
              .trim()
              .toLowerCase() === headCode.toLowerCase()
          const nestDepth = isHeadCatch ? headCatchDepth : input.depth + 1
          logDeptGroupWake({
            event: 'nest_enqueue',
            zh: isHeadCatch
              ? `负责人兜底 · ${person.role_name} 未 @ → @${item.person.role_name}`
              : `嵌套 @ · ${person.role_name} → @${item.person.role_name}`,
            deptId: dept.id,
            agentCode: item.person.agent_code,
            roleName: item.person.role_name,
            sourceMsgId: mentionMsgId,
            detail: {
              fromAgentCode: person.agent_code,
              fromAgentName: person.role_name,
              depth: nestDepth,
              headDefaultCatcher: isHeadCatch,
              goal: String(item.goal || '').slice(0, 160),
            },
          })
          // 嵌套换题也要先 chatAbort：仅靠队列 signal 等不到 chatSend 结束，旧轮会继续跑
          void (async () => {
            const nestCode = String(item.person.agent_code || '').trim()
            if (nestCode) {
              try {
                await interruptAgentRef.current(nestCode, { silent: true })
              } catch {
                /* best-effort */
              }
            }
            try {
              await q.enqueue({
                agentCode: item.person.agent_code,
                roleName: item.person.role_name,
                goal: item.goal,
                depth: nestDepth,
                fromAgentName: person.role_name,
                contextSummary: ctx,
                sourceMsgId: mentionMsgId,
                headDefaultCatcher: isHeadCatch,
                chainKey: isHeadCatch
                  ? `${rootId || bubbleId}|head-catch|${person.agent_code}->${item.person.agent_code}`
                  : deptGroupWakeChainKey(rootId || bubbleId, item.person.agent_code, {
                      fromAgentCode: person.agent_code,
                      goal: item.goal,
                    }),
              })
            } catch (err: unknown) {
              logDeptGroupWake({
                event: 'enqueue_fail',
                level: 'error',
                zh: `嵌套入队失败 · @${item.person.role_name}：${String(
                  (err as { message?: string })?.message || err || '失败',
                )}`,
                deptId: dept.id,
                agentCode: item.person.agent_code,
                roleName: item.person.role_name,
                sourceMsgId: mentionMsgId,
              })
            }
          })()
        }
        return {}
      } catch (e: unknown) {
        if (!aliveRef.current || input.signal.aborted) return {}
        if (isWakeBusyError(e)) {
          logDeptGroupWake({
            event: 'run_busy',
            level: 'warn',
            zh: `对方正忙 · @${person.role_name}，将排队重试`,
            deptId: dept.id,
            agentCode: person.agent_code,
            roleName: person.role_name,
            jobId: input.jobId,
            detail: { error: String((e as { message?: string })?.message || e) },
          })
          // 排队态不进对话气泡（摘要轨 / 本轮待回复条已有）；清掉空占位，等真正开跑再建
          setMsgs((prev) => prev.filter((m) => m.id !== bubbleId || !!String(m.text || '').trim()))
          bubbleByJobRef.current.delete(input.jobId)
          return { busy: true, error: String((e as { message?: string })?.message || e) }
        }
        const msg = String((e as { message?: string })?.message || e || '点名失败')
        logDeptGroupWake({
          event: 'run_fail',
          level: 'error',
          zh: `开跑失败 · @${person.role_name}：${msg}`,
          deptId: dept.id,
          agentCode: person.agent_code,
          roleName: person.role_name,
          jobId: input.jobId,
          sourceMsgId: input.sourceMsgId,
          detail: { error: msg, bubbleId },
        })
        patchMsg(bubbleId, {
          text: `未能回复：${msg}`,
          streaming: false,
          liveTool: '',
          error: true,
        })
        toast(`点名失败：${msg}`, 'error')
        return { error: msg }
      } finally {
        if (agentLc) {
          const cur = liveWorkSessionByAgentRef.current.get(agentLc)
          if (cur && workSessionKey && cur === workSessionKey) {
            liveWorkSessionByAgentRef.current.delete(agentLc)
          }
        }
      }
    },
    [appendMsg, dept.id, dept.name, patchMsg, shellSessionKey, streamBodyIntoBubble],
  )

  const runWakeJobRef = useRef(runWakeJob)
  runWakeJobRef.current = runWakeJob

  useEffect(() => {
    const wakeSigByJob = new Map<string, string>()
    // 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
    // 叫醒队列旁路持久化实例。transport 直接走网关 HTTP：
    // 失败（后端未重启到该版本 / 401 / 网络断）由 DeptGroupWakePersist 内部吞掉，
    // 群聊行为与改造前一致——这是「不破坏现有前端」的硬要求。
    const persistWake = new DeptGroupWakePersist({
      transport: {
        post: (path, body) => gatewayProxy('POST', path, body),
        get: (path, query) => gatewayProxy('GET', path, null, query),
      },
      onError: (where, err) => {
        console.warn('[dept-group] wake persist failed', where, err)
      },
    })
    const q = new DeptGroupWakeQueue({
      run: (input) => runWakeJobRef.current(input),
      onChange: (jobs) => {
        // 审计：queued/running/done/failed 变迁落盘（运维「群聊」页可读）。
        // 必须先于 aliveRef 拦截：dispose 产生的「已取消」终态也落盘，
        // 否则审计页成员永远卡在排队中/回复中。
        const changed = diffWakeJobTransitions(wakeSigByJob, jobs)
        for (const j of changed) {
          logDeptGroupWake({
            event: 'status',
            level: j.status === 'failed' ? 'warn' : 'info',
            zh: `状态 · @${j.roleName || j.agentCode} → ${j.status}${
              j.error ? `（${j.error}）` : ''
            }`,
            deptId: dept.id,
            deptName: deptNameRef.current,
            agentCode: j.agentCode,
            roleName: j.roleName,
            jobId: j.id,
            sourceMsgId: j.sourceMsgId,
            detail: {
              status: j.status,
              attempts: j.attempts,
              error: j.error || undefined,
              goal: String(j.goal || '').slice(0, 160),
            },
          })
          // 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
          // 旁路持久化：先把「入队」事实抄一份，再同步状态。
          // 全部 best-effort（persist 内部吞异常），失败只退化成今天的行为。
          void persistWake.recordEnqueue({
            jobId: j.id,
            deptId: dept.id,
            agentCode: j.agentCode,
            roleName: j.roleName,
            goal: j.goal,
            depth: j.depth,
            sourceMsgId: j.sourceMsgId,
          })
          void persistWake.recordStatus({
            jobId: j.id,
            status: j.status,
            error: j.error,
            requeue: j.status === 'queued' && j.attempts > 0,
          })
          void persistDeptGroupWakeEvent({
            deptId: dept.id,
            deptName: deptNameRef.current,
            jobId: j.id,
            agentCode: j.agentCode,
            roleName: j.roleName,
            status: j.status,
            attempts: j.attempts,
            goal: j.goal,
            error: j.error,
            sourceMsgId: j.sourceMsgId,
            ts: j.updatedAt || Date.now(),
          }).catch((err) => {
            console.warn('[dept-group] persist wake event failed', j.id, err)
          })
        }
        if (!aliveRef.current) return
        setWakeJobs(jobs)
        // 排队只挂摘要轨 /「本轮待回复」；对话区仅在 running 时占位（避免满屏「排队中」）
        const queuedIds = new Set(
          jobs.filter((j) => j.status === 'queued').map((j) => j.id),
        )
        if (queuedIds.size) {
          setMsgs((prev) => {
            let changed = false
            const next = prev.filter((m) => {
              const jid = String(m.wakeJobId || '')
              if (!jid || !queuedIds.has(jid)) return true
              if (m.streaming && !String(m.text || '').trim()) {
                bubbleByJobRef.current.delete(jid)
                changed = true
                return false
              }
              return true
            })
            return changed ? next : prev
          })
        }
        const placeholders: GroupChatMsg[] = []
        for (const j of jobs) {
          if (j.status !== 'running') continue
          if (bubbleByJobRef.current.has(j.id)) continue
          const bubbleId = `agent-${j.agentCode}-${j.id}`
          bubbleByJobRef.current.set(j.id, bubbleId)
          placeholders.push({
            id: bubbleId,
            kind: 'agent',
            agentCode: j.agentCode,
            agentName: j.roleName,
            text: '',
            ts: j.updatedAt || Date.now(),
            streaming: true,
            liveTool: '回复中…',
            workSessionKey: workSessionKeyForSpeaker(dept.id, j.agentCode),
            wakeJobId: j.id,
          })
        }
        if (placeholders.length) {
          setMsgs((prev) => {
            const ids = new Set(prev.map((m) => m.id))
            const add = placeholders.filter((p) => !ids.has(p.id))
            if (!add.length) return prev
            for (const m of add) {
              persistMsgRef.current(m, 'streaming')
              logDeptGroupWake({
                event: 'bubble',
                zh: `气泡占位 · @${m.agentName || m.agentCode}（回复中）`,
                deptId: dept.id,
                agentCode: m.agentCode,
                roleName: m.agentName,
                jobId: m.wakeJobId,
                detail: { bubbleId: m.id },
              })
            }
            return [...prev, ...add]
          })
        }
        for (const j of jobs) {
          if (j.status !== 'failed') continue
          const bid = bubbleByJobRef.current.get(j.id)
          if (!bid) continue
          setMsgs((prev) => {
            let finalized: GroupChatMsg | null = null
            const next = prev.map((m) => {
              if (m.id !== bid) return m
              if (!m.streaming && m.text && !/排队|正忙|重试/.test(m.text)) return m
              finalized = {
                ...m,
                text: `「${j.roleName}」持续忙碌，稍后再 @。${j.error ? `（${j.error}）` : ''}`,
                streaming: false,
                liveTool: '',
                error: true,
              }
              return finalized
            })
            if (finalized) persistMsgRef.current(finalized)
            return next
          })
        }
      },
    })
    wakeQueueRef.current = q
    persistWakeRef.current = persistWake
    // 冷启动 / 重挂：只作废旁路残留，绝不 claim+enqueue。
    // 旧逻辑把心跳超时回收的 running→queued 再自动重跑，表现为
    // 「每次打开客户端就莫名其妙给某人发消息、对方开始干活」。
    // 用户点停/关客户端后不应在下次打开时复活点名。
    let abandonCancelled = false
    void (async () => {
      try {
        const pending = await persistWake.loadPending(dept.id)
        if (abandonCancelled || !pending.length) return
        const seenAgents = new Set<string>()
        for (const p of pending) {
          if (abandonCancelled) return
          const code = String(p.agent_code || '').trim()
          if (!code || seenAgents.has(code)) continue
          seenAgents.add(code)
          // 先 claim 再 failed：占住队头，避免并发标签页又领走重跑
          const claimed = await persistWake.claim(dept.id, code, 'evopanel-abandon')
          const jobId = String(claimed?.job_id || p.job_id || '').trim()
          if (!jobId) continue
          void persistWake.recordStatus({
            jobId,
            status: 'failed',
            error: '客户端打开，未自动续跑',
          })
        }
      } catch (err) {
        console.warn('[dept-group] wake abandon-on-open failed', err)
      }
    })()
    return () => {
      abandonCancelled = true
      q.dispose()
      if (wakeQueueRef.current === q) wakeQueueRef.current = null
      if (persistWakeRef.current === persistWake) persistWakeRef.current = null
    }
    // 只跟部门 id：persistMsg/name 变化不得重建队列，否则进行中点名会被 dispose→「已取消」
  }, [dept.id])

  const enqueueWake = useCallback(
    (opts: {
      person: HomeCmdPerson
      goal: string
      depth: number
      contextSummary?: string
      fromAgentName?: string
      stewardMode?: boolean
      headDefaultCatcher?: boolean
      sourceMsgId?: string
      chainKey?: string
    }) => {
      const q = wakeQueueRef.current
      if (!q) return Promise.reject(new Error('叫醒队列未就绪'))
      return q.enqueue({
        agentCode: opts.person.agent_code,
        roleName: opts.person.role_name,
        goal: opts.goal,
        depth: opts.depth,
        contextSummary: opts.contextSummary,
        fromAgentName: opts.fromAgentName,
        stewardMode: opts.stewardMode,
        headDefaultCatcher: opts.headDefaultCatcher,
        sourceMsgId: opts.sourceMsgId,
        chainKey: opts.chainKey,
      })
    },
    [],
  )

  /** 打断某人：停队列轮次 + chatAbort sticky 会话；可立刻再 @ 插话 */
  const interruptAgent = useCallback(
    async (agentCode: string, opts?: { silent?: boolean }) => {
      const code = String(agentCode || '').trim()
      if (!code) return
      const q = wakeQueueRef.current
      const ids = q?.cancelAgent(code, '已打断') || []
      // running 轮次要等 execute 收尾才变 failed；先旁路落 failed，
      // 避免关客户端后心跳超时再被当成「可恢复」任务。
      const persist = persistWakeRef.current
      if (persist && ids.length) {
        for (const jobId of ids) {
          void persist.recordStatus({
            jobId,
            status: 'failed',
            error: '已打断',
          })
        }
      }
      // 优先 abort 正在跑的代际 sticky；再兜底逻辑键 / ensure 指针
      const abortKeys = new Set<string>()
      const live = liveWorkSessionByAgentRef.current.get(code.toLowerCase())
      if (live) abortKeys.add(live)
      const logical = workSessionKeyForSpeaker(dept.id, code)
      if (logical) abortKeys.add(logical)
      try {
        const ensured = await ensureDeptMemberWorkSessionKey(dept.id, code, {
          maybeRollover: false,
        })
        if (ensured.sessionKey) abortKeys.add(ensured.sessionKey)
      } catch {
        /* ignore */
      }
      await Promise.all(
        [...abortKeys].map(async (sk) => {
          try {
            await api.chatAbort(sk, undefined, {
              userInitiated: true,
              skipRunIdle: true,
            })
          } catch {
            /* best-effort */
          }
        }),
      )
      const sk = live || logical
      if (ids.length) {
        const dropPlaceholder = (text: string) => {
          const t = String(text || '').trim()
          return !t || t === '（已打断）'
        }
        setMsgs((prev) =>
          prev.flatMap((m) => {
            if (!m.streaming) return [m]
            const hitJob = !!(m.wakeJobId && ids.includes(m.wakeJobId))
            const hitSpeaker = !m.wakeJobId && m.agentCode === code
            if (!hitJob && !hitSpeaker) return [m]
            if (dropPlaceholder(m.text)) return []
            return [{ ...m, streaming: false, liveTool: '', error: false }]
          }),
        )
        for (const id of ids) bubbleByJobRef.current.delete(id)
      }
      const name =
        rosterRef.current.find((m) => m.agent_code === code)?.role_name ||
        membersRef.current.find((m) => m.agent_code === code)?.role_name ||
        code
      logDeptGroupWake({
        event: 'interrupt',
        zh: `打断 · @${name}`,
        deptId: dept.id,
        agentCode: code,
        roleName: name,
        detail: { jobIds: ids, workSessionKey: sk },
      })
      if (!opts?.silent) toast(`已打断 ${name}`, 'info')
    },
    [dept.id],
  )
  interruptAgentRef.current = interruptAgent

  const interruptAllActive = useCallback(async () => {
    const codes = wakeQueueRef.current?.activeAgentCodes() || []
    if (!codes.length) {
      toast('当前没有正在回复的人', 'info')
      return
    }
    await Promise.all(codes.map((code) => interruptAgent(code, { silent: true })))
    toast(codes.length === 1 ? '已打断' : `已打断 ${codes.length} 人`, 'info')
  }, [interruptAgent])

  const anyWakeActive = useMemo(
    () => wakeJobs.some((j) => j.status === 'queued' || j.status === 'running'),
    [wakeJobs],
  )

  const insertMention = useCallback(
    (person: HomeCmdPerson) => {
      const ta = inputRef.current
      const token = `@${person.role_name} `
      if (!ta) {
        setDraft((d) => `${d}${token}`)
        setMentionOpen(false)
        setMentionFilter('')
        return
      }
      const start = ta.selectionStart ?? draft.length
      const before = draft.slice(0, start)
      const after = draft.slice(start)
      const at = before.lastIndexOf('@')
      const next =
        at >= 0 && !/\s/.test(before.slice(at + 1))
          ? `${before.slice(0, at)}${token}${after}`
          : `${before}${token}${after}`
      setDraft(next)
      setMentionOpen(false)
      setMentionFilter('')
      requestAnimationFrame(() => {
        ta.focus()
        const pos = (at >= 0 ? at : start) + token.length
        ta.setSelectionRange(pos, pos)
      })
    },
    [draft],
  )

  /* 摘要名单「@点名」事件 → 插入本区输入框 */
  useEffect(() => {
    const onInsert = (ev: Event) => {
      const detail = (ev as CustomEvent<DeptGroupInsertMentionDetail>).detail
      if (!detail) return
      if (String(detail.deptId || '').trim() !== String(dept.id || '').trim()) return
      const code = String(detail.agentCode || '').trim()
      if (!code) return
      const person =
        rosterRef.current.find((m) => m.agent_code === code) ||
        ({
          agent_code: code,
          role_name: String(detail.roleName || '').trim() || code,
          department: '',
          reports_to: '',
          status: '',
          busy: false,
          summary: '',
        } as HomeCmdPerson)
      insertMention(person)
    }
    window.addEventListener(DEPT_GROUP_INSERT_MENTION_EVENT, onInsert as EventListener)
    return () => {
      window.removeEventListener(DEPT_GROUP_INSERT_MENTION_EVENT, onInsert as EventListener)
    }
  }, [dept.id, insertMention])

  /* 把排队/回复中同步给摘要名单：以气泡 streaming 为准，避免父任务等嵌套时假「回复中」 */
  useEffect(() => {
    const map: DeptGroupLiveMap = {}
    const activity: DeptGroupLiveActivityMap = {}
    const streamingByJob = new Map<string, boolean>()
    const streamingCodes = new Set<string>()
    for (const m of msgs) {
      if (m.kind !== 'agent') continue
      const code = String(m.agentCode || '').trim()
      if (!code) continue
      if (m.wakeJobId) streamingByJob.set(m.wakeJobId, !!m.streaming)
      if (m.streaming) {
        streamingCodes.add(code)
        map[code] = 'running'
        const line = streamingToolLiveLine(m)
        if (line) activity[code] = line
      }
    }
    for (const j of wakeJobs) {
      const code = String(j.agentCode || '').trim()
      if (!code) continue
      if (j.status === 'queued') {
        if (map[code] !== 'running') map[code] = 'queued'
        continue
      }
      if (j.status !== 'running') continue
      // 该 job 气泡已定稿 → 本人不再算回复中（嵌套接力另有自己的 job）
      if (streamingByJob.has(j.id) && streamingByJob.get(j.id) === false) continue
      if (streamingCodes.has(code) || !streamingByJob.has(j.id)) {
        map[code] = 'running'
      }
    }
    setDeptGroupLiveMap(dept.id, map)
    setDeptGroupLiveActivity(dept.id, activity)
  }, [dept.id, wakeJobs, msgs])

  useEffect(() => {
    const id = dept.id
    return () => {
      clearDeptGroupLiveMap(id)
    }
  }, [dept.id])

  const onDraftChange = (value: string) => {
    setDraft(value)
    const ta = inputRef.current
    const caret = ta?.selectionStart ?? value.length
    const before = value.slice(0, caret)
    const m = before.match(/@([^\s@]*)$/)
    if (m) {
      setMentionOpen(true)
      setMentionFilter(m[1] || '')
    } else {
      setMentionOpen(false)
      setMentionFilter('')
    }
  }

  const handleSend = async () => {
    const text = draft.trim()
    if (!text || sending) return
    enableDeptGroupTtsFromUserGesture(
      msgsRef.current.map((m) => ({
        id: m.id,
        kind: m.kind,
        agentCode: m.agentCode,
        text: m.text,
        streaming: m.streaming,
        error: m.error,
        ts: m.ts,
      })),
    )
    setTtsMuted(isDeptGroupTtsMuted())
    const mentioned = parseMentions(text, roster)
    const goal = stripLeadingMentions(text, mentioned)
    const headCode = String(dept.head_agent_code || '').trim()
    const headMember = headCode
      ? members.find((m) => m.agent_code === headCode) ||
        roster.find((m) => m.agent_code === headCode)
      : null
    const fallbackMember =
      members.find((m) => m.agent_code && m.agent_code !== headCode) || members[0] || null
    const { targets, viaSteward, viaHeadDefault } = resolveDeptGroupWakeTargets(mentioned, {
      deptName: dept.name,
      head: headMember
        ? { agent_code: headMember.agent_code, role_name: headMember.role_name }
        : headCode
          ? {
              agent_code: headCode,
              role_name: String(dept.head_role_name || '').trim() || headCode,
            }
          : null,
      fallback: fallbackMember
        ? { agent_code: fallbackMember.agent_code, role_name: fallbackMember.role_name }
        : null,
    })
    const now = Date.now()
    const userMsgId = `user-${now}`
    logDeptGroupWake({
      event: 'send',
      level: targets.length ? 'info' : 'warn',
      zh: targets.length
        ? `发送 · 点名 ${targets.map((p) => `@${p.role_name}`).join(' ')}${
            viaHeadDefault ? '（负责人承接）' : viaSteward ? '（管家兜底）' : ''
          }`
        : '发送 · 未能解析到叫醒目标',
      deptId: dept.id,
      deptName: dept.name,
      sourceMsgId: userMsgId,
      detail: {
        viaSteward,
        viaHeadDefault,
        mentioned: mentioned.map((m) => m.agent_code),
        targets: targets.map((p) => ({ code: p.agent_code, name: p.role_name })),
        textPreview: text.slice(0, 160),
      },
    })
    appendMsg({
      id: userMsgId,
      kind: 'user',
      text,
      ts: now,
      mentions: mentioned.map((m) => m.agent_code),
    })
    setDraft('')
    setMentionOpen(false)
    setSending(true)

    try {
      // 群近期发言作首轮提示；每人 sticky 会话自带多轮 harness 历史
      // 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
      // 原实现写死「最近 8 条 × 每条 240 字」——条数与真实上下文压力无关：
      // 8 条长的和 8 条短的能差好几倍 token。改成按 token 预算从新往旧累加。
      const recentCtx = buildRecentGroupContext(msgsRef.current)
      // 插话：先 abort sticky 会话；队列侧 enqueue 也会换题打断，只接最新一条。
      const activeCodes = new Set(wakeQueueRef.current?.activeAgentCodes() || [])
      const toInterrupt = targets
        .map((p) => String(p.agent_code || '').trim())
        .filter((c) => c && activeCodes.has(c))
      if (toInterrupt.length) {
        await Promise.all(toInterrupt.map((c) => interruptAgent(c, { silent: true })))
      }
      // 用户未 @ → 部门负责人（始终）；@ 多人 → 各人开跑（无排队，再 @ 即换题）。
      // 「员工说话也接」开关只影响员工嵌套兜底，不挡用户。
      // 入队即解锁：不 await 整轮回复，否则输入框被锁到所有目标说完（busy 退避可拖几分钟）。
      void Promise.all(
        targets.map((person) =>
          enqueueWake({
            person,
            goal:
              viaSteward || viaHeadDefault
                ? text
                : extractMentionGoal(text, person) || goal || text,
            contextSummary: recentCtx,
            depth: 0,
            stewardMode: viaSteward,
            headDefaultCatcher: viaHeadDefault,
            sourceMsgId: userMsgId,
            // 首轮也占坑：后面成员再 @ 同一人会被 nestSeen 丢掉
            chainKey: deptGroupWakeChainKey(userMsgId, person.agent_code),
          }).catch((e: unknown) => {
            const msg = String((e as { message?: string })?.message || e || '失败')
            logDeptGroupWake({
              event: 'enqueue_fail',
              level: 'error',
              zh: `入队失败 · @${person.role_name}：${msg}`,
              deptId: dept.id,
              deptName: dept.name,
              agentCode: person.agent_code,
              roleName: person.role_name,
              sourceMsgId: userMsgId,
              detail: { error: msg },
            })
            appendMsg({
              id: `sys-err-${Date.now()}-${person.agent_code}`,
              kind: 'system',
              text: `点名 @${person.role_name} 失败：${msg}`,
              ts: Date.now(),
              error: true,
            })
            toast(`点名失败：${msg}`, 'error')
          }),
        ),
      ).catch(() => {
        /* 各目标已自行提示 */
      })
    } finally {
      setSending(false)
    }
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // 中文 IME 组合中：Enter 是选词/上屏确认，不是发送；候选导航同样不触发
    if (e.nativeEvent.isComposing || (e.nativeEvent as { keyCode?: number }).keyCode === 229) return
    if (mentionOpen && mentionCandidates.length) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        e.stopPropagation()
        setMentionHi((i) => (i + 1) % mentionCandidates.length)
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        e.stopPropagation()
        setMentionHi((i) => (i - 1 + mentionCandidates.length) % mentionCandidates.length)
        return
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault()
        e.stopPropagation()
        const pick = mentionCandidates[mentionHi] || mentionCandidates[0]
        if (pick) insertMention(pick)
        return
      }
      if (e.key === 'Tab') {
        e.preventDefault()
        e.stopPropagation()
        const pick = mentionCandidates[mentionHi] || mentionCandidates[0]
        if (pick) insertMention(pick)
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        setMentionOpen(false)
        return
      }
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void handleSend()
      return
    }
  }

  const onClickMsg = (msg: GroupChatMsg) => {
    const code = msg.agentCode || (msg.mentions && msg.mentions[0]) || ''
    if (!code) return
    void loadThread(code)
  }

  const isMain = variant === 'main'

  /* 主区：随内容增高，不低于 V4 壳起步高度 */
  useEffect(() => {
    if (!isMain) return
    const el = inputRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.max(el.scrollHeight, 56)}px`
  }, [draft, isMain])

  return (
    <div
      className={`evo-home-cmd__gc-wrap${!isMain && threadPerson ? ' has-thread' : ''}${
        isMain ? ' evo-home-cmd__gc-wrap--main' : ''
      }`}
    >
      <div
        className={
          isMain
            ? 'dept-im'
            : `evo-home-cmd__detail evo-home-cmd__detail--${dept.accent} evo-home-cmd__gc`
        }
        aria-label={`${dept.name} 群聊`}
      >
        {isMain ? (
          <header className="dept-im__head dept-im__head--dept">
            <button
              type="button"
              className="dept-im__avatar-btn"
              title="编辑部门"
              aria-label={`编辑 ${dept.name}`}
              onClick={() => {
                void showEditDeptModal(dept)
              }}
            >
              <DeptAvatar
                avatar={dept.avatar}
                deptId={dept.id}
                avatarRev={dept.avatar_rev}
                name={dept.name}
                size={36}
                title={dept.name}
              />
            </button>
            <div className="dept-im__titles">
              <div className="dept-im__title-row">
                <h3 className="dept-im__title">{dept.name}</h3>
                {roster.length ? (
                  <span className="evo-home-cmd__gc-badge">{roster.length} 人</span>
                ) : null}
                <button
                  type="button"
                  className="dept-im__edit-btn"
                  title="编辑部门"
                  aria-label={`编辑 ${dept.name}`}
                  onClick={() => {
                    void showEditDeptModal(dept)
                  }}
                >
                  <Pencil size={14} strokeWidth={1.75} />
                </button>
              </div>
              <p className="dept-im__sub">
                {dept.head_role_name ? `负责人 ${dept.head_role_name}` : '部门群聊'}
                {!ttsMuted && ttsUtterance?.code ? (
                  <>
                    {' · '}
                    <span className="dept-im__tts-hint">
                      正在播 ·{' '}
                      {roster.find((p) => p.agent_code === ttsUtterance.code)?.role_name ||
                        ttsUtterance.code}
                    </span>
                  </>
                ) : null}
              </p>
            </div>
            <div className="dept-im__head-actions">
              <button
                type="button"
                className={`dept-im__pref-switch${wakePrefs.autoHeadCatch ? ' is-on' : ''}`}
                role="switch"
                title={
                  wakePrefs.autoHeadCatch
                    ? '开着：员工说话没@人时，负责人也会接。关掉后，员工没@就不叫负责人'
                    : '关着：员工说话没@人时，负责人不接。打开后，负责人会自动接住'
                }
                aria-checked={wakePrefs.autoHeadCatch}
                aria-label={
                  wakePrefs.autoHeadCatch ? '关闭：员工说话也接' : '开启：员工说话也接'
                }
                onClick={() => {
                  const next = saveDeptGroupWakePrefs({
                    autoHeadCatch: !wakePrefs.autoHeadCatch,
                  })
                  setWakePrefs(next)
                  toast(
                    next.autoHeadCatch
                      ? '已打开：员工说话没@人时，负责人会接'
                      : '已关闭：员工说话没@人时，负责人不接',
                  )
                }}
              >
                <span className="dept-im__pref-switch-label">员工说话也接</span>
                <span className="dept-im__pref-switch-track" aria-hidden>
                  <span className="dept-im__pref-switch-knob" />
                </span>
              </button>
              {ttsUtterance && !ttsMuted ? (
                <button
                  type="button"
                  className="dept-im__tts-btn is-on"
                  title="停止当前播报"
                  aria-label="停止当前播报"
                  onClick={() => {
                    stopDeptGroupTts()
                    setTtsUtterance(null)
                  }}
                >
                  <Square size={16} strokeWidth={2} fill="currentColor" />
                </button>
              ) : null}
              <button
                type="button"
                className={`dept-im__tts-btn${!ttsMuted ? ' is-on' : ''}`}
                title={ttsMuted ? '开启语音播报' : '静音语音播报（停播且不自动续播）'}
                aria-pressed={!ttsMuted}
                aria-label={ttsMuted ? '开启语音播报' : '静音语音播报'}
                onClick={() => {
                  const snapshot = msgsRef.current.map((m) => ({
                    id: m.id,
                    kind: m.kind,
                    agentCode: m.agentCode,
                    text: m.text,
                    streaming: m.streaming,
                    error: m.error,
                    ts: m.ts,
                  }))
                  const nextMuted = toggleDeptGroupTtsMuted(snapshot)
                  setTtsMuted(nextMuted)
                  if (!nextMuted) {
                    void reloadTtsAgents().then((agents) => {
                      void syncDeptGroupTts({
                        deptId: dept.id,
                        open: true,
                        messages: snapshot,
                        agents: agents as Array<{ agent_code?: string }>,
                      })
                    })
                  }
                }}
              >
                {ttsMuted ? <VolumeX size={18} strokeWidth={1.75} /> : <Volume2 size={18} strokeWidth={1.75} />}
              </button>
            </div>
          </header>
        ) : (
          <>
            <header className="evo-home-cmd__detail-head">
              <div className="evo-home-cmd__detail-titles">
                <div className="evo-home-cmd__detail-title-row">
                  <button
                    type="button"
                    className="evo-home-cmd__detail-dept-avatar-btn"
                    title="编辑部门"
                    aria-label={`编辑 ${dept.name}`}
                    onClick={() => {
                      void showEditDeptModal(dept)
                    }}
                  >
                    <DeptAvatar
                      avatar={dept.avatar}
                      deptId={dept.id}
                      avatarRev={dept.avatar_rev}
                      name={dept.name}
                      size={36}
                      title={dept.name}
                      className="evo-home-cmd__detail-dept-avatar"
                    />
                  </button>
                  <h3 className="evo-home-cmd__detail-title">
                    {dept.name}
                    {roster.length ? (
                      <span className="evo-home-cmd__gc-badge">{roster.length} 人</span>
                    ) : null}
                  </h3>
                  <button
                    type="button"
                    className="evo-home-cmd__detail-edit"
                    title="编辑部门"
                    aria-label={`编辑 ${dept.name}`}
                    onClick={() => {
                      void showEditDeptModal(dept)
                    }}
                  >
                    <Pencil className="evo-home-ic" size={14} strokeWidth={1.75} />
                  </button>
                </div>
              </div>
              <button type="button" className="evo-home-cmd__detail-close" aria-label="关闭" onClick={onClose}>
                <X className="evo-home-ic" />
              </button>
            </header>
            <div className="evo-home-cmd__gc-members" aria-label="成员">
              {roster.map((m) => {
                const steward = isDeptGroupStewardCode(m.agent_code)
                const onDuty = steward ? true : isPersonOnDuty(m)
                return (
                  <button
                    key={m.agent_code}
                    type="button"
                    className={`evo-home-cmd__gc-chip${threadCode === m.agent_code ? ' is-active' : ''}${
                      m.busy ? ' is-busy' : ''
                    }${onDuty ? ' is-on-duty' : ' is-off-duty'}${steward ? ' is-steward' : ''}`}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={(e) => {
                      // 双击开线程时 DOM 会先派发两次 click，第二跳不再插 @
                      if (e.detail >= 2) return
                      insertMention(m)
                    }}
                    onContextMenu={(e) => {
                      e.preventDefault()
                      e.stopPropagation()
                      insertMention(m)
                    }}
                    onDoubleClick={() => void loadThread(m.agent_code)}
                    title={`${m.role_name} · ${steward ? '群管家' : personDutyLabel(m)} · 右键 @点名`}
                  >
                    <span
                      className="evo-home-cmd__gc-chip-avatar"
                      title={`${m.role_name} · 资料 · 右键 @点名`}
                      onClick={(e) => {
                        e.stopPropagation()
                        openProfile(m, e.clientX, e.clientY)
                      }}
                      onContextMenu={(e) => {
                        e.preventDefault()
                        e.stopPropagation()
                        insertMention(m)
                      }}
                    >
                      <EmployeeStageAvatar
                        agentCode={m.agent_code}
                        title={m.role_name}
                        size={22}
                        busy={!!m.busy}
                      />
                    </span>
                    <span className="evo-home-cmd__gc-chip-name">{m.role_name}</span>
                    <span className="evo-home-cmd__gc-chip-state">
                      {steward ? '群管家' : personDutyLabel(m)}
                    </span>
                  </button>
                )
              })}
              {!roster.length ? <span className="evo-home-cmd__gc-empty-hint">暂无成员</span> : null}
            </div>
          </>
        )}

        {isMain && wakeJobs.some((j) => j.status === 'queued' || j.status === 'running') ? (
          <div className="dept-im__wake-rail" aria-label="本轮待回复">
            <span className="dept-im__wake-rail-label">本轮待回复</span>
            {collapseWakeJobsForRail(
              wakeJobs.filter((j) => j.status === 'queued' || j.status === 'running'),
            ).map((j) => (
                <span key={j.id} className={`dept-im__wake-rail-chip is-${j.status}`}>
                  <button
                    type="button"
                    className="dept-im__wake-rail-main"
                    title={j.goal || j.roleName}
                    onClick={() => {
                      if (j.agentCode) {
                        openEmployeeProcess({
                          agent_code: j.agentCode,
                          role_name: j.roleName || j.agentCode,
                        })
                      }
                    }}
                  >
                    <EmployeeStageAvatar
                      agentCode={j.agentCode}
                      title={j.roleName}
                      size={16}
                      busy={j.status === 'running'}
                    />
                    <span className="dept-im__wake-rail-who">{j.roleName || j.agentCode}</span>
                    <span className="dept-im__wake-rail-st">
                      {j.status === 'queued' ? '排队中' : '回复中'}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="dept-im__wake-rail-stop"
                    title={`打断 ${j.roleName || j.agentCode}`}
                    aria-label={`打断 ${j.roleName || j.agentCode}`}
                    onClick={() => {
                      if (j.agentCode) void interruptAgent(j.agentCode)
                    }}
                  >
                    <Square size={10} strokeWidth={2.5} fill="currentColor" aria-hidden />
                  </button>
                </span>
              ))}
          </div>
        ) : null}

        <div className="evo-home-cmd__gc-timeline" ref={listRef} role="log" aria-live="polite">
          {!msgs.length ? (
            <div className="evo-home-cmd__gc-empty">
              {(() => {
                const headLabel =
                  dept.head_role_name ||
                  members.find((m) => m.agent_code === dept.head_agent_code)?.role_name ||
                  members[0]?.role_name ||
                  '负责人'
                return isMain
                  ? `直接说，「${headLabel}」会回；要指定谁就 @TA`
                  : `直接说，「${headLabel}」会回；或 @成员`
              })()}
            </div>
          ) : (
            msgs
              .filter(
                (msg) =>
                  !(isMain && isNoiseSystemMsg(msg)) &&
                  String(msg.text || '').trim() !== '（已打断）' &&
                  // 主群：空「回复中」交给顶部轨；有正文/工具行再进时间线
                  !(isMain && isEmptyLivePlaceholder(msg)),
              )
              .flatMap((msg, idx, list) => {
                const speakerName = resolveMsgAgentName(msg, roster)
                const who =
                  msg.kind === 'user'
                    ? selfName
                    : msg.kind === 'system'
                      ? '系统'
                      : msg.fromAgentName
                        ? `${speakerName} ← ${msg.fromAgentName}`
                        : speakerName
                const clickable = !!(msg.agentCode || msg.mentions?.length)
                const prevTs = idx > 0 ? list[idx - 1]?.ts : null
                const timeLabel =
                  isMain && shouldShowTimeSep(prevTs, msg.ts) ? formatChatTime(msg.ts) : ''
                const timeNode = timeLabel ? (
                  <div key={`t-${msg.id}`} className="dept-im__time-sep" role="separator">
                    {timeLabel}
                  </div>
                ) : null

                if (isMain && msg.kind === 'system') {
                  return [
                    timeNode,
                    <div key={msg.id} className="dept-im__sys-sep" role="status">
                      {msg.text}
                    </div>,
                  ].filter(Boolean)
                }

                if (isMain && msg.kind !== 'system') {
                  const agentName = resolveMsgAgentName(msg, roster)
                  const groupSk =
                    String(shellSessionKey || '').trim() || deptChatSessionKey(dept.id)
                  return [
                    timeNode,
                    <div
                      key={msg.id}
                      className={`dept-im__row dept-im__row--${msg.kind}${msg.streaming ? ' is-streaming' : ''}${
                        msg.error ? ' is-error' : ''
                      }`}
                    >
                      {msg.kind === 'agent' && msg.agentCode ? (
                        <button
                          type="button"
                          className="dept-im__avatar-btn"
                          title={`${agentName} · 左键资料 · 右键 @点名`}
                          aria-label={`查看 ${agentName} 资料；右键点名`}
                          onClick={(e) => {
                            e.stopPropagation()
                            openProfile(
                              {
                                agent_code: msg.agentCode!,
                                role_name: agentName,
                                busy: !!msg.streaming,
                              },
                              e.clientX,
                              e.clientY,
                            )
                          }}
                          onContextMenu={(e) => {
                            e.preventDefault()
                            e.stopPropagation()
                            const code = String(msg.agentCode || '').trim()
                            if (!code) return
                            const known = roster.find((m) => m.agent_code === code)
                            insertMention(
                              known ||
                                ({
                                  agent_code: code,
                                  role_name: agentName,
                                  department: '',
                                  reports_to: '',
                                  status: '',
                                  busy: !!msg.streaming,
                                  summary: '',
                                } as HomeCmdPerson),
                            )
                          }}
                        >
                          <EmployeeStageAvatar
                            agentCode={msg.agentCode}
                            title={agentName}
                            size={36}
                            busy={!!msg.streaming}
                          />
                        </button>
                      ) : null}
                      <div className="dept-im__stack">
                        {/* 微信式：仅成员显示名字；自己气泡不写昵称 */}
                        {msg.kind === 'agent' ? (
                          <div className="dept-im__head-line">
                            {msg.agentCode ? (
                              <span
                                className="dept-im__head-name is-clickable"
                                title={`${agentName} · 左键资料 · 右键 @点名`}
                                onClick={(e) => {
                                  e.stopPropagation()
                                  openProfile(
                                    { agent_code: msg.agentCode!, role_name: agentName },
                                    e.clientX,
                                    e.clientY,
                                  )
                                }}
                                onContextMenu={(e) => {
                                  e.preventDefault()
                                  e.stopPropagation()
                                  const code = String(msg.agentCode || '').trim()
                                  if (!code) return
                                  const known = roster.find((m) => m.agent_code === code)
                                  insertMention(
                                    known ||
                                      ({
                                        agent_code: code,
                                        role_name: agentName,
                                        department: '',
                                        reports_to: '',
                                        status: '',
                                        busy: false,
                                        summary: '',
                                      } as HomeCmdPerson),
                                  )
                                }}
                              >
                                {agentName}
                              </span>
                            ) : (
                              <span className="dept-im__head-name">{agentName}</span>
                            )}
                          </div>
                        ) : null}
                        <div className="dept-im__bubble-wrap">
                          <button
                            type="button"
                            className={`dept-im__bubble dept-im__bubble--${msg.kind}${
                              clickable ? ' is-clickable' : ''
                            }`}
                            onClick={() => onClickMsg(msg)}
                            disabled={!clickable}
                            aria-label={
                              msg.kind === 'agent'
                                ? `${agentName}${msg.streaming ? ' · 回复中' : ''}`
                                : undefined
                            }
                          >
                            <div className="dept-im__bubble-text">
                              {(() => {
                                if (!msg.streaming) {
                                  return (
                                    <>
                                      {renderTextWithMentions(msg.text, roster)}
                                      <DeptGroupAttachmentBlock
                                        attachments={msg.attachments}
                                        sessionKey={groupSk}
                                      />
                                    </>
                                  )
                                }
                                const live = streamingBubbleContent(msg)
                                if (live.kind === 'text') {
                                  return (
                                    <>
                                      {renderTextWithMentions(live.text, roster)}
                                      <span className="evo-home-cmd__gc-caret" aria-hidden />
                                    </>
                                  )
                                }
                                if (live.kind === 'tool') {
                                  return (
                                    <span className="evo-home-cmd__gc-thinking is-live">
                                      {live.text}
                                    </span>
                                  )
                                }
                                return (
                                  <span className="evo-home-cmd__gc-thinking is-live is-pending">
                                    <span className="dept-im__live-dot" aria-hidden />
                                    回复中
                                  </span>
                                )
                              })()}
                            </div>
                          </button>
                          {!msg.streaming ? <DeptGroupCopyBtn text={msg.text} /> : null}
                        </div>
                        {msg.streaming && streamingToolLiveLine(msg) ? (
                          <div
                            className="dept-im__live-line is-active"
                            title={streamingToolLiveLine(msg)}
                          >
                            <span className="dept-im__live-dot" aria-hidden />
                            {streamingToolLiveLine(msg)}
                          </div>
                        ) : null}
                        {!msg.streaming && msg.text ? (
                          <MentionDispatchStrip
                            text={msg.text}
                            members={roster}
                            wakeJobs={stripWakeJobs}
                            sourceMsgId={msg.id}
                            msgs={msgs}
                          />
                        ) : null}
                      </div>
                      {msg.kind === 'user' ? (
                        <SelfChatAvatar
                          me={selfMe}
                          gatewayBase={selfGatewayBase}
                          name={selfName}
                        />
                      ) : null}
                    </div>,
                  ].filter(Boolean)
                }

                const asideSk =
                  String(shellSessionKey || '').trim() || deptChatSessionKey(dept.id)
                return (
                  <div
                    key={msg.id}
                    className={`evo-home-cmd__gc-msg evo-home-cmd__gc-msg--${msg.kind}${
                      clickable ? ' is-clickable' : ''
                    }${msg.streaming ? ' is-streaming' : ''}${msg.error ? ' is-error' : ''}`}
                  >
                    {msg.kind === 'user' ? null : (
                      <div className="evo-home-cmd__gc-msg-meta">
                        <span className="evo-home-cmd__gc-msg-who">{who}</span>
                      </div>
                    )}
                    <div className="dept-im__bubble-wrap evo-home-cmd__gc-msg-wrap">
                      <button
                        type="button"
                        className="evo-home-cmd__gc-msg-hit"
                        onClick={() => onClickMsg(msg)}
                        disabled={!clickable}
                        aria-label={
                          msg.kind === 'agent'
                            ? `${who}${msg.streaming ? ' · 回复中' : ''}`
                            : undefined
                        }
                      >
                        <div className="evo-home-cmd__gc-msg-text">
                          {(() => {
                            if (!msg.streaming) {
                              return (
                                <>
                                  {renderTextWithMentions(
                                    msg.text,
                                    roster,
                                    'evo-home-cmd__gc-mention',
                                  )}
                                  <DeptGroupAttachmentBlock
                                    attachments={msg.attachments}
                                    sessionKey={asideSk}
                                  />
                                </>
                              )
                            }
                            const live = streamingBubbleContent(msg)
                            if (live.kind === 'text') {
                              return (
                                <>
                                  {renderTextWithMentions(
                                    live.text,
                                    roster,
                                    'evo-home-cmd__gc-mention',
                                  )}
                                  <span className="evo-home-cmd__gc-caret" aria-hidden />
                                </>
                              )
                            }
                            if (live.kind === 'tool') {
                              return (
                                <span className="evo-home-cmd__gc-thinking is-live">
                                  {live.text}
                                </span>
                              )
                            }
                            return (
                              <span className="evo-home-cmd__gc-thinking is-live is-pending">
                                回复中
                              </span>
                            )
                          })()}
                        </div>
                      </button>
                      {!msg.streaming ? <DeptGroupCopyBtn text={msg.text} /> : null}
                    </div>
                    {msg.streaming && streamingToolLiveLine(msg) ? (
                      <div
                        className="evo-home-cmd__gc-live-line is-active"
                        title={streamingToolLiveLine(msg)}
                      >
                        {streamingToolLiveLine(msg)}
                      </div>
                    ) : null}
                    {!msg.streaming && msg.text ? (
                      <MentionDispatchStrip
                        text={msg.text}
                        members={roster}
                        wakeJobs={stripWakeJobs}
                        sourceMsgId={msg.id}
                        msgs={msgs}
                      />
                    ) : null}
                  </div>
                )
              })
          )}
        </div>

        <div
          className={
            isMain
              ? 'dept-im__composer react-chat-composer'
              : 'evo-home-cmd__gc-composer'
          }
        >
          {mentionOpen && mentionCandidates.length ? (
            <ul
              ref={mentionListRef}
              className="evo-home-cmd__gc-mention-list"
              role="listbox"
              aria-label="选择要 @ 的成员"
            >
              {mentionCandidates.map((m, idx) => (
                <li
                  key={m.agent_code}
                  role="option"
                  aria-selected={idx === mentionHi}
                  data-mention-hi={idx === mentionHi ? '1' : undefined}
                >
                  <button
                    type="button"
                    className={idx === mentionHi ? 'is-hi' : undefined}
                    onMouseDown={(e) => e.preventDefault()}
                    onMouseEnter={() => setMentionHi(idx)}
                    onClick={() => insertMention(m)}
                  >
                    <EmployeeStageAvatar agentCode={m.agent_code} title={m.role_name} size={22} />
                    <span className="evo-home-cmd__gc-mention-name">{m.role_name}</span>
                    <small className="evo-home-cmd__gc-mention-duty">{personDutyLabel(m)}</small>
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
          {isMain ? (
            /* 主区：复用 V4 composer 壳层视觉；发送仍走群聊 @ 叫醒，不接 AG-UI ChatComposer */
            <div className="react-chat-composer-shell">
              <div className="react-chat-input-wrap">
                <textarea
                  ref={inputRef}
                  className="react-chat-input"
                  rows={2}
                  value={draft}
                  placeholder={`直接说事交给${dept.head_role_name || '负责人'}；或 @成员点名…`}
                  onChange={(e) => onDraftChange(e.target.value)}
                  onKeyDown={onKeyDown}
                  disabled={sending}
                />
              </div>
              <div className="react-chat-composer-toolbar">
                <div className="react-chat-composer-leading">
                  <span className="dept-im__composer-hint">
                    {anyWakeActive
                      ? '可直接插话：再 @ 会打断并接最新一句'
                      : '@ 点名成员，各自回复'}
                  </span>
                </div>
                <div className="react-chat-composer-trailing">
                  {anyWakeActive ? (
                    <button
                      type="button"
                      className="react-chat-icon-send-btn dept-im__composer-stop"
                      onClick={() => void interruptAllActive()}
                      title="打断所有正在回复的人"
                      aria-label="全部打断"
                    >
                      <Square size={16} strokeWidth={2.25} fill="currentColor" aria-hidden />
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className="react-chat-icon-send-btn"
                    onClick={() => void handleSend()}
                    disabled={!draft.trim() || sending}
                    title={sending ? '派发中…' : '发送（Enter）'}
                    aria-label="发送"
                  >
                    {sending ? (
                      <Loader2 className="evo-home-ic evo-home-cmd__gc-spin" />
                    ) : (
                      <svg
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        width="18"
                        height="18"
                        aria-hidden="true"
                      >
                        <path d="M12 19V5" />
                        <path d="M5 12l7-7 7 7" />
                      </svg>
                    )}
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <div className="evo-home-cmd__gc-composer-box">
              <textarea
                ref={inputRef}
                className="evo-home-cmd__gc-input"
                rows={2}
                value={draft}
                placeholder={`直接说事交给${dept.head_role_name || '负责人'}，或 @成员…`}
                onChange={(e) => onDraftChange(e.target.value)}
                onKeyDown={onKeyDown}
                disabled={sending}
              />
              {anyWakeActive ? (
                <button
                  type="button"
                  className="evo-home-cmd__gc-send dept-im__composer-stop"
                  onClick={() => void interruptAllActive()}
                  title="打断所有正在回复的人"
                  aria-label="全部打断"
                >
                  <Square className="evo-home-ic" fill="currentColor" />
                  打断
                </button>
              ) : null}
              <button
                type="button"
                className="evo-home-cmd__gc-send"
                onClick={() => void handleSend()}
                disabled={!draft.trim() || sending}
                aria-label="发送"
              >
                {sending ? (
                  <Loader2 className="evo-home-ic evo-home-cmd__gc-spin" />
                ) : (
                  <Send className="evo-home-ic" />
                )}
                发送
              </button>
            </div>
          )}
        </div>
      </div>

      {/* 主区成员名单迁到右上角摘要「群聊」tab，不再占侧轨 */}
      {!isMain && threadPerson ? (
        <aside className="evo-home-cmd__detail evo-home-cmd__gc-thread" aria-label={`${threadPerson.role_name} 对话`}>
          <header className="evo-home-cmd__detail-head">
            <div className="evo-home-cmd__detail-titles">
              <div className="evo-home-cmd__detail-title-row">
                <h3 className="evo-home-cmd__detail-title">{threadPerson.role_name}</h3>
                <span className="evo-home-cmd__detail-online">
                  <span
                    className={`evo-home-cmd__status${isPersonOnDuty(threadPerson) ? ' is-on' : ' is-off'}`}
                  />
                  {personDutyLabel(threadPerson)}
                </span>
              </div>
            </div>
            <button
              type="button"
              className="evo-home-cmd__detail-close"
              aria-label="关闭对话"
              onClick={() => {
                setThreadCode(null)
                setThreadLines([])
              }}
            >
              <X className="evo-home-ic" />
            </button>
          </header>
          <div className="evo-home-cmd__gc-thread-body">
            {threadLoading ? (
              <div className="evo-home-cmd__gc-empty">加载对话中…</div>
            ) : !threadLines.length ? (
              <div className="evo-home-cmd__gc-empty">暂无对话记录。</div>
            ) : (
              threadLines.map((line) => (
                <div
                  key={line.id}
                  className={`evo-home-cmd__gc-thread-line evo-home-cmd__gc-thread-line--${line.role}`}
                >
                  <div className="evo-home-cmd__gc-msg-meta">
                    <span className="evo-home-cmd__gc-msg-who">
                      {line.role === 'user' || line.role === 'human'
                        ? '用户/派工'
                        : line.role === 'system'
                          ? '系统'
                          : threadPerson.role_name}
                    </span>
                    <span className="evo-home-cmd__gc-msg-time">{formatClock(line.ts)}</span>
                  </div>
                  <div className="evo-home-cmd__gc-msg-text">{line.text}</div>
                </div>
              ))
            )}
          </div>
          <button
            type="button"
            className="evo-home-cmd__detail-btn"
            onClick={() => onOpenEmployeePage(threadPerson.agent_code)}
          >
            打开员工页跟进 →
          </button>
        </aside>
      ) : null}

      {/* 成员资料卡：头像/名字点击 → 身份信息；过程、@、编辑收进卡内动作 */}
      {profile ? (
        <div className="dept-im__profile-mask" onMouseDown={() => setProfile(null)}>
          <div
            className="dept-im__profile"
            style={{
              left: Math.max(8, Math.min(profile.x + 8, window.innerWidth - 296)),
              top: Math.max(8, Math.min(profile.y + 8, window.innerHeight - 288)),
            }}
            onMouseDown={(e) => e.stopPropagation()}
          >
            <header className="dept-im__profile-head">
              <EmployeeStageAvatar
                agentCode={profile.person.agent_code}
                title={profile.person.role_name}
                size={44}
                busy={!!profile.person.busy}
              />
              <div className="dept-im__profile-titles">
                <div className="dept-im__profile-name">
                  {profile.person.role_name}
                  {isDeptGroupStewardCode(profile.person.agent_code) ? (
                    <span className="dept-im__profile-badge">群管家</span>
                  ) : null}
                </div>
                <div className="dept-im__profile-state">
                  <span
                    className={`dept-im__profile-dot${
                      profile.person.busy ||
                      getDeptMemberLivePhase(dept.id, profile.person.agent_code) !== 'idle'
                        ? ' is-busy'
                        : ''
                    }`}
                    aria-hidden
                  />
                  {deptMemberLiveLabel(
                    getDeptMemberLivePhase(dept.id, profile.person.agent_code),
                  ) ||
                    (profile.person.busy ? '忙碌' : personDutyLabel(profile.person))}
                  {profile.person.department ? (
                    <span className="dept-im__profile-dept">{profile.person.department}</span>
                  ) : null}
                </div>
              </div>
            </header>
            {profile.person.summary ? (
              <p className="dept-im__profile-summary">{profile.person.summary}</p>
            ) : null}
            <footer className="dept-im__profile-actions">
              <button
                type="button"
                className="dept-im__profile-btn"
                onClick={() => {
                  setProfile(null)
                  openEmployeeProcess(profile.person)
                }}
              >
                {getDeptMemberLivePhase(dept.id, profile.person.agent_code) !== 'idle'
                  ? '查看实时过程'
                  : '实时过程'}
              </button>
              <button
                type="button"
                className="dept-im__profile-btn"
                onClick={() => {
                  setProfile(null)
                  insertMention(profile.person)
                }}
              >
                @点名
              </button>
              <button
                type="button"
                className="dept-im__profile-btn"
                onClick={() => {
                  setProfile(null)
                  onOpenEmployeePage(profile.person.agent_code)
                }}
              >
                查看资料
              </button>
            </footer>
          </div>
        </div>
      ) : null}
    </div>
  )
}
