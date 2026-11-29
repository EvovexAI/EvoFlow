/**
 * 部门群聊：按人串行的轻量叫醒。
 * - 多人可并行；同一 agent 同时只跑一轮
 * - busy/409 入队重试，不丢
 * - **无排队语义**：同人再被点名 → 打断当前轮，只接最新一条对话
 */
import { logDeptGroupWake } from './dept-group-wake-log.js'

export type WakeJobStatus = 'queued' | 'running' | 'done' | 'failed'

export type WakeJobSnapshot = {
  id: string
  agentCode: string
  roleName: string
  goal: string
  status: WakeJobStatus
  attempts: number
  error?: string
  /** 触发这条叫醒的消息（用于派工条对状态） */
  sourceMsgId?: string
  /** 无人 @ 时由负责人默认承接 */
  headDefaultCatcher?: boolean
  /**
   * 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
   * 恢复队列时需要它们才能重建防环语义：depth 决定「是不是新一轮用户点名」，
   * chainKey 决定 A→B→C 是否成环。没有这两个字段，刷新后恢复出来的任务
   * 会把「嵌套叫醒」当成「用户点名」，从而绕开防环。
   */
  depth?: number
  chainKey?: string
  updatedAt: number
}

export type WakeEnqueueInput = {
  agentCode: string
  roleName: string
  goal: string
  depth: number
  fromAgentName?: string
  stewardMode?: boolean
  /** 无人 @ 时由部门负责人默认承接 */
  headDefaultCatcher?: boolean
  contextSummary?: string
  sourceMsgId?: string
  /** A→B 防环键；已存在则跳过 */
  chainKey?: string
  /**
   * 恢复队列时必须传入后端 claim 得到的 job_id。
   * 不传会 mint 新 id → claim 行永远 running，超时回收后又被重跑（切进群聊像自动再发）。
   */
  id?: string
}

export type WakeRunInput = WakeEnqueueInput & {
  jobId: string
  attempt: number
  signal: { aborted: boolean }
}

export type WakeRunResult = {
  /** 是否因对方忙需重试 */
  busy?: boolean
  error?: string
}

const MAX_ATTEMPTS = 4
const BUSY_BACKOFF_MS = [1500, 3000, 6000, 10000]
/** Soft cap so endless @ spam doesn't blow the next turn prompt. */
const MERGED_GOAL_MAX_CHARS = 4000

export function isWakeBusyError(err: unknown): boolean {
  const msg = String((err as { message?: string })?.message || err || '')
  // 「busy / 执行任务 / 409」这类裸子串会把无关报错（端口 4090、无权执行任务…）
  // 误判成对方忙并白等四轮退避，所以只认明确的忙碌语义。
  return /already running|正在巡检|正在工作|正在执行|\bbusy\b|\b409\b/i.test(msg)
}

export function normalizeWakeGoal(goal: string): string {
  return String(goal || '')
    .replace(/\s+/g, ' ')
    .trim()
    .toLowerCase()
    .slice(0, 160)
}

/** 把后到的点名事由拼进已有排队目标（去重 / 包含关系时不堆第二份）。 */
export function appendWakeGoal(existing: string, next: string): string {
  const a = String(existing || '').trim()
  const b = String(next || '').trim()
  if (!b) return a
  if (!a) return b
  if (a === b) return a
  if (normalizeWakeGoal(a) === normalizeWakeGoal(b)) {
    return a.length >= b.length ? a : b
  }
  if (a.includes(b)) return a
  if (b.includes(a)) return b
  const merged = `${a}\n\n——\n\n${b}`
  if (merged.length <= MERGED_GOAL_MAX_CHARS) return merged
  const keep = MERGED_GOAL_MAX_CHARS - b.length - 12
  if (keep < 80) return b.slice(0, MERGED_GOAL_MAX_CHARS)
  return `${a.slice(0, keep).trimEnd()}\n\n——\n\n${b}`
}

/**
 * 「本轮待回复」轨：同人最多「回复中 + 一条排队中」两态；多条排队压成一座。
 * 队列侧已一人一座；此函数兜住历史多 job / 恢复竞态的多余芯片。
 */
export function collapseWakeJobsForRail(jobs: WakeJobSnapshot[]): WakeJobSnapshot[] {
  const runningBy = new Map<string, WakeJobSnapshot>()
  const queuedBy = new Map<string, WakeJobSnapshot>()
  for (const j of jobs || []) {
    const code = String(j?.agentCode || '').trim()
    if (!code) continue
    if (j.status === 'running') {
      const prev = runningBy.get(code)
      if (!prev || (j.updatedAt || 0) >= (prev.updatedAt || 0)) runningBy.set(code, j)
      continue
    }
    if (j.status !== 'queued') continue
    const prev = queuedBy.get(code)
    if (!prev) {
      queuedBy.set(code, j)
      continue
    }
    const prevLen = String(prev.goal || '').length
    const nextLen = String(j.goal || '').length
    if (nextLen > prevLen || (nextLen === prevLen && (j.updatedAt || 0) >= (prev.updatedAt || 0))) {
      queuedBy.set(code, j)
    }
  }
  const codes = new Set([...runningBy.keys(), ...queuedBy.keys()])
  const out: WakeJobSnapshot[] = []
  for (const code of codes) {
    const run = runningBy.get(code)
    const queued = queuedBy.get(code)
    if (run) out.push(run)
    if (queued) out.push(queued)
  }
  return out.sort((a, b) => (a.updatedAt || 0) - (b.updatedAt || 0))
}

type InternalJob = WakeEnqueueInput & {
  id: string
  status: WakeJobStatus
  attempts: number
  error?: string
  enqueuedAt: number
  updatedAt: number
  /** cancelAgent 已点名打断：禁止再被同文 merge 吃掉新的插话 */
  interrupted?: boolean
  resolve: () => void
  reject: (e: unknown) => void
}

export type DeptGroupWakeQueueOpts = {
  run: (input: WakeRunInput) => Promise<WakeRunResult | void>
  onChange?: (jobs: WakeJobSnapshot[]) => void
  /** 测试可注入 */
  now?: () => number
  sleep?: (ms: number, signal: { aborted: boolean }) => Promise<void>
}

function defaultSleep(ms: number, signal: { aborted: boolean }): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve()
      return
    }
    const t = setTimeout(() => {
      clearInterval(poll)
      resolve()
    }, ms)
    // dispose/abort 期间提前醒来，别睡满退避再退出
    const poll = setInterval(() => {
      if (signal.aborted) {
        clearTimeout(t)
        clearInterval(poll)
        resolve()
      }
    }, 250)
  })
}

export class DeptGroupWakeQueue {
  private readonly run: DeptGroupWakeQueueOpts['run']
  private readonly onChange?: DeptGroupWakeQueueOpts['onChange']
  private readonly now: () => number
  private readonly sleep: (ms: number, signal: { aborted: boolean }) => Promise<void>
  private readonly queues = new Map<string, InternalJob[]>()
  private readonly pumping = new Set<string>()
  private readonly nestSeen = new Set<string>()
  private readonly all = new Map<string, InternalJob>()
  private aborted = false
  private seq = 0
  /** 按人打断代数：running 的 signal 看到代数变大即停，随后仍可再入队 */
  private readonly agentCancelGen = new Map<string, number>()

  constructor(opts: DeptGroupWakeQueueOpts) {
    this.run = opts.run
    this.onChange = opts.onChange
    this.now = opts.now || (() => Date.now())
    this.sleep = opts.sleep || defaultSleep
  }

  reset() {
    this.aborted = false
    this.queues.clear()
    this.pumping.clear()
    this.nestSeen.clear()
    this.all.clear()
    this.agentCancelGen.clear()
    this.emit()
  }

  dispose() {
    this.aborted = true
    for (const job of this.all.values()) {
      if (job.status === 'queued') {
        // 尚未开跑：直接取消
        job.status = 'failed'
        job.error = '已取消'
        job.updatedAt = this.now()
        job.reject(new Error('已取消'))
      }
      // running：不在这里 reject。等 execute 收尾——
      // run 已产出则 resolve（群气泡可落盘），否则再失败。
    }
    this.queues.clear()
    this.pumping.clear()
    this.emit()
  }

  /** 是否有排队中或回复中的任务（给停止钮） */
  hasActive(): boolean {
    for (const j of this.all.values()) {
      if (j.status === 'queued' || j.status === 'running') return true
    }
    return false
  }

  activeAgentCodes(): string[] {
    const out: string[] = []
    const seen = new Set<string>()
    for (const j of this.all.values()) {
      if (j.status !== 'queued' && j.status !== 'running') continue
      const code = String(j.agentCode || '').trim()
      if (!code || seen.has(code)) continue
      seen.add(code)
      out.push(code)
    }
    return out
  }

  /**
   * 打断某人：清掉排队 + 让正在跑的一轮看到 signal.aborted。
   * 队列保持可用，随后可立刻再 @ 入队（插话）。
   */
  cancelAgent(agentCode: string, reason = '已打断'): string[] {
    const code = String(agentCode || '').trim()
    if (!code) return []
    const gen = (this.agentCancelGen.get(code) || 0) + 1
    this.agentCancelGen.set(code, gen)
    const cancelledIds: string[] = []
    const now = this.now()
    for (const job of this.all.values()) {
      if (job.agentCode !== code) continue
      if (job.status === 'queued') {
        if (job.chainKey) this.nestSeen.delete(job.chainKey)
        job.status = 'failed'
        job.error = reason
        job.updatedAt = now
        cancelledIds.push(job.id)
        try {
          job.reject(new Error(reason))
        } catch {
          /* ignore */
        }
        this.drop(job)
      } else if (job.status === 'running') {
        // running：execute 循环读 signal；标记 interrupted，避免插话再 @ 同文被 merge 进垂死轮
        cancelledIds.push(job.id)
        job.interrupted = true
        job.updatedAt = now
        if (job.chainKey) this.nestSeen.delete(job.chainKey)
      }
    }
    // 清掉该人排队列表里已 failed 的残留引用
    const list = (this.queues.get(code) || []).filter((j) => j.status === 'queued' || j.status === 'running')
    this.queues.set(code, list)
    this.emit()
    return cancelledIds
  }

  /** 打断当前所有排队/回复中的人；不关闭队列 */
  cancelAllActive(reason = '已打断'): string[] {
    const codes = this.activeAgentCodes()
    const ids: string[] = []
    for (const code of codes) {
      ids.push(...this.cancelAgent(code, reason))
    }
    return ids
  }

  snapshot(): WakeJobSnapshot[] {
    return [...this.all.values()]
      .map((j) => ({
        id: j.id,
        agentCode: j.agentCode,
        roleName: j.roleName,
        goal: j.goal,
        status: j.status,
        attempts: j.attempts,
        error: j.error,
        sourceMsgId: j.sourceMsgId,
        headDefaultCatcher: !!j.headDefaultCatcher,
        // 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
        // 必须透出，否则恢复队列时防环语义丢失
        depth: j.depth,
        chainKey: j.chainKey,
        updatedAt: j.updatedAt,
      }))
      .sort((a, b) => a.updatedAt - b.updatedAt)
  }

  /** 按 agent 取最新一条活跃/终态任务（派工条用） */
  latestByAgent(agentCode: string, sourceMsgId?: string): WakeJobSnapshot | null {
    const code = String(agentCode || '').trim()
    if (!code) return null
    const rows = this.snapshot().filter((j) => {
      if (j.agentCode !== code) return false
      if (sourceMsgId && j.sourceMsgId && j.sourceMsgId !== sourceMsgId) return false
      return true
    })
    if (!rows.length) return null
    return rows[rows.length - 1]
  }

  enqueue(input: WakeEnqueueInput): Promise<void> {
    if (this.aborted) return Promise.reject(new Error('队列已关闭'))
    const agentCode = String(input.agentCode || '').trim()
    if (!agentCode) return Promise.reject(new Error('缺少员工'))
    const goal = String(input.goal || '').trim()
    if (!goal) return Promise.reject(new Error('缺少任务'))

    // 新一轮用户点名（depth=0）：清掉上一轮的嵌套防环，允许小V再次 @ 同一人
    // （旧逻辑成功后 nestSeen 永不释放 → 正式包里第二次 @技术总监 完全没气泡）
    if (Number(input.depth) === 0) {
      this.nestSeen.clear()
    }

    if (input.chainKey && this.nestSeen.has(input.chainKey)) {
      // 同轮内同链已叫醒过 → 跳过；失败会从 nestSeen 剔除，允许再试
      logDeptGroupWake({
        event: 'enqueue_skip',
        level: 'warn',
        zh: `入队跳过·防环 · @${input.roleName || agentCode}（同链已叫醒）`,
        agentCode,
        roleName: input.roleName,
        sourceMsgId: input.sourceMsgId,
        detail: {
          reason: 'nest_seen',
          chainKey: input.chainKey,
          depth: input.depth,
          goal: goal.slice(0, 160),
        },
      })
      return Promise.resolve()
    }

    const now = this.now()

    // 无排队：同人已有执行中/待开跑 → 一律打断，只认本条最新对话。
    // （status=queued 只是「打断后等旧轮收尾」的瞬态，不对外承诺排队座。）
    const prior = (this.queues.get(agentCode) || []).filter(
      (j) => j.status === 'queued' || (j.status === 'running' && !j.interrupted),
    )
    if (prior.length) {
      this.cancelAgent(agentCode, '已换题')
      logDeptGroupWake({
        event: 'enqueue_skip',
        zh: `换题打断 · @${input.roleName || agentCode} → 接最新一条`,
        agentCode,
        roleName: input.roleName,
        sourceMsgId: input.sourceMsgId,
        detail: {
          reason: 'barge_in_latest',
          depth: input.depth,
          cancelled: prior.map((j) => j.id),
          goal: goal.slice(0, 160),
        },
      })
    }

    const reuseId = String(input.id || '').trim()
    if (reuseId && this.all.has(reuseId)) {
      const existing = this.all.get(reuseId)!
      // 终态同 id：允许恢复路径再挂；仍在跑则并入 Promise
      if (existing.status === 'queued' || existing.status === 'running') {
        logDeptGroupWake({
          event: 'enqueue_skip',
          zh: `入队跳过·同 id · @${input.roleName || agentCode}`,
          agentCode,
          roleName: input.roleName,
          jobId: reuseId,
          sourceMsgId: input.sourceMsgId || existing.sourceMsgId,
          detail: { reason: 'same_job_id', status: existing.status },
        })
        return new Promise((resolve, reject) => {
          const prevResolve = existing.resolve
          const prevReject = existing.reject
          existing.resolve = () => {
            prevResolve()
            resolve()
          }
          existing.reject = (e) => {
            prevReject(e)
            reject(e)
          }
        })
      }
    }

    return new Promise((resolve, reject) => {
      const id = reuseId || `wake-${agentCode}-${++this.seq}-${now}`
      const job: InternalJob = {
        ...input,
        agentCode,
        goal,
        id,
        status: 'queued',
        attempts: 0,
        enqueuedAt: now,
        updatedAt: now,
        resolve,
        reject,
      }
      this.all.set(id, job)
      const list = (this.queues.get(agentCode) || []).filter(
        (j) => j.status === 'queued' || j.status === 'running',
      )
      list.push(job)
      this.queues.set(agentCode, list)
      logDeptGroupWake({
        event: 'enqueue',
        zh: `开跑 · @${input.roleName || agentCode}（depth=${input.depth}）`,
        agentCode,
        roleName: input.roleName,
        jobId: id,
        sourceMsgId: input.sourceMsgId,
        detail: {
          depth: input.depth,
          stewardMode: !!input.stewardMode,
          headDefaultCatcher: !!input.headDefaultCatcher,
          fromAgentName: input.fromAgentName || undefined,
          goal: goal.slice(0, 160),
        },
      })
      this.emit()
      void this.pump(agentCode)
    })
  }

  private emit() {
    try {
      this.onChange?.(this.snapshot())
    } catch {
      /* ignore */
    }
  }

  private async pump(agentCode: string) {
    if (this.aborted || this.pumping.has(agentCode)) return
    this.pumping.add(agentCode)
    try {
      while (!this.aborted) {
        const list = this.queues.get(agentCode) || []
        const job = list.find((j) => j.status === 'queued')
        if (!job) break
        await this.execute(job)
      }
    } finally {
      this.pumping.delete(agentCode)
    }
  }

  private async execute(job: InternalJob) {
    // 活视图：aborted 每次读取都取当前值。快照对象会在 execute 开始时定格，
    // run 回调里的「重挂/切部门即停」分支将永远不触发。
    // 另：cancelAgent 抬高代数 → 本轮 signal 变 true，下一轮 enqueue 用新代数不受影响。
    const queue = this
    const startCancelGen = this.agentCancelGen.get(job.agentCode) || 0
    const signal: { aborted: boolean } = {
      get aborted() {
        if (queue.aborted) return true
        return (queue.agentCancelGen.get(job.agentCode) || 0) > startCancelGen
      },
    }
    // 开始执行时占坑，防止并行重复叫醒；失败再释放
    if (job.chainKey) {
      if (this.nestSeen.has(job.chainKey)) {
        job.status = 'done'
        job.updatedAt = this.now()
        this.emit()
        job.resolve()
        this.drop(job)
        return
      }
      this.nestSeen.add(job.chainKey)
    }
    while (!this.aborted) {
      job.status = 'running'
      job.attempts += 1
      job.updatedAt = this.now()
      job.error = undefined
      this.emit()

      try {
        const result = await this.run({
          jobId: job.id,
          attempt: job.attempts,
          agentCode: job.agentCode,
          roleName: job.roleName,
          goal: job.goal,
          depth: job.depth,
          fromAgentName: job.fromAgentName,
          stewardMode: job.stewardMode,
          headDefaultCatcher: job.headDefaultCatcher,
          contextSummary: job.contextSummary,
          sourceMsgId: job.sourceMsgId,
          signal,
        })
        // 跑完已有正文/定稿时，组件 dispose 不应再打成「已取消」
        // （员工 sticky 会话常已产出，只是群 UI 被重挂）
        if ((this.aborted || signal.aborted) && (result?.busy || result?.error)) {
          if (job.chainKey) this.nestSeen.delete(job.chainKey)
          job.status = 'failed'
          job.error = result.error || '已取消'
          job.updatedAt = this.now()
          this.emit()
          job.reject(new Error(job.error))
          this.drop(job)
          return
        }
        if (this.aborted || signal.aborted) {
          job.status = 'done'
          job.updatedAt = this.now()
          this.emit()
          job.resolve()
          this.drop(job)
          return
        }
        if (result?.busy) {
          if (job.attempts >= MAX_ATTEMPTS) {
            if (job.chainKey) this.nestSeen.delete(job.chainKey)
            job.status = 'failed'
            job.error = result.error || '对方持续忙碌'
            job.updatedAt = this.now()
            this.emit()
            job.reject(new Error(`对方持续忙碌：${job.error}`))
            this.drop(job)
            return
          }
          job.status = 'queued'
          job.error = result.error || '正忙，排队重试'
          job.updatedAt = this.now()
          this.emit()
          const wait = BUSY_BACKOFF_MS[Math.min(job.attempts - 1, BUSY_BACKOFF_MS.length - 1)]
          await this.sleep(wait, signal)
          continue
        }
        if (result?.error) {
          if (job.chainKey) this.nestSeen.delete(job.chainKey)
          job.status = 'failed'
          job.error = result.error
          job.updatedAt = this.now()
          this.emit()
          job.reject(new Error(result.error))
          this.drop(job)
          return
        }
        job.status = 'done'
        job.updatedAt = this.now()
        this.emit()
        job.resolve()
        this.drop(job)
        return
      } catch (e) {
        if (this.aborted) {
          if (job.chainKey) this.nestSeen.delete(job.chainKey)
          job.status = 'failed'
          job.error = '已取消'
          job.updatedAt = this.now()
          this.emit()
          job.reject(e)
          this.drop(job)
          return
        }
        if (isWakeBusyError(e) && job.attempts < MAX_ATTEMPTS) {
          job.status = 'queued'
          job.error = String((e as { message?: string })?.message || e || '正忙')
          job.updatedAt = this.now()
          this.emit()
          const wait = BUSY_BACKOFF_MS[Math.min(job.attempts - 1, BUSY_BACKOFF_MS.length - 1)]
          await this.sleep(wait, signal)
          continue
        }
        if (job.chainKey) this.nestSeen.delete(job.chainKey)
        job.status = 'failed'
        job.error = String((e as { message?: string })?.message || e || '失败')
        job.updatedAt = this.now()
        this.emit()
        job.reject(e)
        this.drop(job)
        return
      }
    }
  }

  private drop(job: InternalJob) {
    const list = this.queues.get(job.agentCode) || []
    this.queues.set(
      job.agentCode,
      list.filter((j) => j.id !== job.id),
    )
    // 保留终态快照一会儿给 UI；不从 all 删除，reset/dispose 时清
  }
}
