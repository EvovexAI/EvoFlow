import { describe, expect, it } from 'vitest'
import {
  DeptGroupWakeQueue,
  appendWakeGoal,
  collapseWakeJobsForRail,
  isWakeBusyError,
  normalizeWakeGoal,
} from '../src/react/lib/dept-group-wake-queue.ts'

describe('dept-group-wake-queue helpers', () => {
  it('detects busy errors', () => {
    expect(isWakeBusyError(new Error('409 already running'))).toBe(true)
    expect(isWakeBusyError(new Error('正在巡检'))).toBe(true)
    expect(isWakeBusyError(new Error('network down'))).toBe(false)
  })

  it('normalizes goals for merge', () => {
    expect(normalizeWakeGoal('  改  报告  ')).toBe('改 报告')
  })

  it('appends distinct goals and skips contained duplicates', () => {
    expect(appendWakeGoal('先改封面', '再补旁白')).toContain('先改封面')
    expect(appendWakeGoal('先改封面', '再补旁白')).toContain('再补旁白')
    expect(appendWakeGoal('完整事由请查收附件', '请查收附件')).toBe('完整事由请查收附件')
    expect(appendWakeGoal('同一句', '同一句')).toBe('同一句')
  })

  it('collapses rail chips: many queued → one; running+queued both kept', () => {
    const out = collapseWakeJobsForRail([
      {
        id: '1',
        agentCode: 'writer',
        roleName: '编剧',
        goal: 'a',
        status: 'queued',
        attempts: 0,
        updatedAt: 1,
      },
      {
        id: '2',
        agentCode: 'writer',
        roleName: '编剧',
        goal: 'longer-goal-b',
        status: 'queued',
        attempts: 0,
        updatedAt: 2,
      },
      {
        id: '3',
        agentCode: 'writer',
        roleName: '编剧',
        goal: 'c',
        status: 'running',
        attempts: 1,
        updatedAt: 3,
      },
      {
        id: '4',
        agentCode: 'storyboard',
        roleName: '分镜',
        goal: 'd',
        status: 'queued',
        attempts: 0,
        updatedAt: 4,
      },
    ])
    expect(out).toHaveLength(3)
    expect(out.filter((j) => j.agentCode === 'writer')).toHaveLength(2)
    expect(out.find((j) => j.agentCode === 'writer' && j.status === 'queued')?.goal).toBe(
      'longer-goal-b',
    )
    expect(out.find((j) => j.agentCode === 'storyboard')?.status).toBe('queued')
  })
})

describe('DeptGroupWakeQueue', () => {
  it('runs different agents in parallel; same agent barge-in keeps only latest', async () => {
    const active = []
    const maxActive = { n: 0 }
    const maxQueuedA = { n: 0 }
    const order = []
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      onChange: (jobs) => {
        const n = jobs.filter((j) => j.agentCode === 'a' && j.status === 'queued').length
        maxQueuedA.n = Math.max(maxQueuedA.n, n)
      },
      run: async (input) => {
        active.push(input.agentCode)
        maxActive.n = Math.max(maxActive.n, active.length)
        order.push(`start:${input.agentCode}:${input.goal}`)
        await sleep(30)
        order.push(`end:${input.agentCode}:${input.goal}`)
        active.splice(active.indexOf(input.agentCode), 1)
      },
    })

    const settled = await Promise.allSettled([
      q.enqueue({ agentCode: 'a', roleName: 'A', goal: 'g1', depth: 0 }),
      q.enqueue({ agentCode: 'a', roleName: 'A', goal: 'g2', depth: 0 }),
      q.enqueue({ agentCode: 'a', roleName: 'A', goal: 'g2b', depth: 0 }),
      q.enqueue({ agentCode: 'b', roleName: 'B', goal: 'g3', depth: 0 }),
    ])
    expect(settled.filter((s) => s.status === 'fulfilled').length).toBeGreaterThanOrEqual(2)
    expect(maxActive.n).toBeLessThanOrEqual(2)
    expect(maxQueuedA.n).toBeLessThanOrEqual(1)
    const aStarts = order.filter((x) => x.startsWith('start:a:'))
    expect(aStarts.at(-1)).toContain('g2b')
    expect(order.some((x) => x.startsWith('start:b:g3'))).toBe(true)
    q.dispose()
  })

  it('retries busy then succeeds', async () => {
    let n = 0
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async () => {
        n += 1
        if (n < 3) return { busy: true, error: 'busy' }
        return {}
      },
    })
    await q.enqueue({ agentCode: 'x', roleName: 'X', goal: 'hello', depth: 0 })
    expect(n).toBe(3)
    const snap = q.snapshot().find((j) => j.agentCode === 'x')
    expect(snap?.status).toBe('done')
    q.dispose()
  })

  it('reuses explicit job id (restore must not mint a second id)', async () => {
    const ids = []
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async (input) => {
        ids.push(input.jobId)
      },
    })
    await q.enqueue({
      id: 'wake-claimed-42',
      agentCode: 'a',
      roleName: '甲',
      goal: '恢复重跑',
      depth: 0,
    })
    expect(ids).toEqual(['wake-claimed-42'])
    const snap = q.snapshot().find((j) => j.agentCode === 'a')
    expect(snap?.id).toBe('wake-claimed-42')
    q.dispose()
  })

  it('再说话 = 打断换题，只开跑最新一条（无排队拼接）', async () => {
    const goals = []
    let release
    const gate = new Promise((r) => {
      release = r
    })
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async (input) => {
        goals.push(input.goal)
        if (goals.length === 1) await gate
      },
    })
    const p1 = q.enqueue({ agentCode: 'x', roleName: 'X', goal: '旧题还在跑', depth: 0 })
    await new Promise((r) => setTimeout(r, 10))
    const p2 = q.enqueue({ agentCode: 'x', roleName: 'X', goal: '中间句', depth: 0 })
    const p3 = q.enqueue({ agentCode: 'x', roleName: 'X', goal: '最新一句', depth: 0 })
    const pending = q.snapshot().filter((j) => j.status === 'queued')
    expect(pending).toHaveLength(1)
    expect(pending[0]?.goal).toBe('最新一句')
    release()
    await Promise.allSettled([p1, p2, p3])
    expect(goals.at(-1)).toBe('最新一句')
    expect(goals.filter((g) => g === '最新一句')).toHaveLength(1)
    expect(goals).not.toContain('中间句')
    q.dispose()
  })

  it('skips duplicate nest chainKey within same turn', async () => {
    const runs = []
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async (input) => {
        runs.push(input.agentCode)
      },
    })
    await q.enqueue({
      agentCode: 'b',
      roleName: 'B',
      goal: 'hi',
      depth: 1,
      chainKey: 'user1|->b',
    })
    // 另一人再 @ 同一目标：同 root|->code 应跳过
    await q.enqueue({
      agentCode: 'b',
      roleName: 'B',
      goal: 'hi again',
      depth: 1,
      chainKey: 'user1|->b',
    })
    expect(runs).toEqual(['b'])
    q.dispose()
  })

  it('allows same nest chain again after a new depth-0 user turn', async () => {
    const runs = []
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async (input) => {
        runs.push(`${input.depth}:${input.agentCode}:${input.goal}`)
      },
    })
    await q.enqueue({
      agentCode: 'tech-director',
      roleName: '技术总监',
      goal: 'first',
      depth: 1,
      chainKey: 'user1|->tech-director',
    })
    // 用户新一轮发言（depth=0）应清 nestSeen，允许再次 @ 技术总监
    await q.enqueue({
      agentCode: 'xiaomi',
      roleName: '小V',
      goal: 'steward turn',
      depth: 0,
    })
    await q.enqueue({
      agentCode: 'tech-director',
      roleName: '技术总监',
      goal: 'second',
      depth: 1,
      chainKey: 'user1|->tech-director',
    })
    expect(runs).toEqual([
      '1:tech-director:first',
      '0:xiaomi:steward turn',
      '1:tech-director:second',
    ])
    q.dispose()
  })

  it('fails after max busy attempts', async () => {
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async () => ({ busy: true, error: 'busy' }),
    })
    await expect(
      q.enqueue({ agentCode: 'x', roleName: 'X', goal: 'hi', depth: 0 }),
    ).rejects.toThrow(/忙/)
    const snap = q.snapshot().find((j) => j.agentCode === 'x')
    expect(snap?.status).toBe('failed')
    expect(snap?.attempts).toBe(4)
    q.dispose()
  })

  it('dispose mid-run with salvaged reply resolves instead of 已取消', async () => {
    let release
    const gate = new Promise((r) => {
      release = r
    })
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async () => {
        await gate
        return {}
      },
    })
    const p = q.enqueue({ agentCode: 'x', roleName: 'X', goal: 'hi', depth: 0 })
    await new Promise((r) => setTimeout(r, 10))
    q.dispose()
    release()
    await expect(p).resolves.toBeUndefined()
    const snap = q.snapshot().find((j) => j.agentCode === 'x')
    expect(snap?.status).toBe('done')
  })

  it('cancelAgent aborts running turn and allows re-enqueue (插话)', async () => {
    let release
    const gate = new Promise((r) => {
      release = r
    })
    const seenAbort = []
    const goals = []
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async (input) => {
        goals.push(input.goal)
        if (input.goal === 'old') {
          await gate
          seenAbort.push(!!input.signal.aborted)
          return {}
        }
        return {}
      },
    })
    const p1 = q.enqueue({ agentCode: 'x', roleName: 'X', goal: 'old', depth: 0 })
    await new Promise((r) => setTimeout(r, 10))
    expect(q.hasActive()).toBe(true)
    expect(q.activeAgentCodes()).toEqual(['x'])
    q.cancelAgent('x', '已打断')
    release()
    await expect(p1).resolves.toBeUndefined()
    expect(seenAbort[0]).toBe(true)
    await q.enqueue({ agentCode: 'x', roleName: 'X', goal: 'new-interject', depth: 0 })
    expect(goals).toEqual(['old', 'new-interject'])
    q.dispose()
  })

  it('enqueue 自身换题打断：同文也会弃旧开新', async () => {
    let release
    const gate = new Promise((r) => {
      release = r
    })
    const goals = []
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async (input) => {
        goals.push(input.goal)
        if (goals.length === 1) {
          await gate
          return {}
        }
        return {}
      },
    })
    const p1 = q.enqueue({ agentCode: 'x', roleName: 'X', goal: '同一句', depth: 0 })
    await new Promise((r) => setTimeout(r, 10))
    const p2 = q.enqueue({ agentCode: 'x', roleName: 'X', goal: '同一句', depth: 0 })
    expect(q.snapshot().filter((j) => j.status === 'queued')).toHaveLength(1)
    release()
    await Promise.allSettled([p1, p2])
    expect(goals).toEqual(['同一句', '同一句'])
    q.dispose()
  })

  it('cancelAllActive clears queued for other agents', async () => {
    let release
    const gate = new Promise((r) => {
      release = r
    })
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async (input) => {
        if (input.agentCode === 'a') {
          await gate
          return {}
        }
        return {}
      },
    })
    const pA = q.enqueue({ agentCode: 'a', roleName: 'A', goal: 'run', depth: 0 })
    const pB = q.enqueue({ agentCode: 'b', roleName: 'B', goal: 'queued', depth: 0 })
    await new Promise((r) => setTimeout(r, 10))
    q.cancelAllActive('已打断')
    release()
    await pA.catch(() => {})
    await pB.catch(() => {})
    expect(q.hasActive()).toBe(false)
    q.dispose()
  })

  it('dispose cancels only queued jobs, not the running salvage path', async () => {
    let release
    const gate = new Promise((r) => {
      release = r
    })
    const started = []
    const q = new DeptGroupWakeQueue({
      sleep: async () => {},
      run: async (input) => {
        started.push(input.goal)
        await gate
        return {}
      },
    })
    const p1 = q.enqueue({ agentCode: 'x', roleName: 'X', goal: 'first', depth: 0 })
    await new Promise((r) => setTimeout(r, 10))
    const p2 = q.enqueue({ agentCode: 'x', roleName: 'X', goal: 'second', depth: 0 })
    await new Promise((r) => setTimeout(r, 10))
    expect(started).toEqual(['first'])
    q.dispose()
    await expect(p2).rejects.toThrow(/已取消/)
    release()
    await expect(p1).resolves.toBeUndefined()
  })
})
