import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import {
  bumpSessionRuntimeNotify,
  clearSessionRuntime,
  commitActiveSessionRuntime,
  deriveSessionRecoveryPhase,
  dispatchSessionTurnEvent,
  flushPendingSessionRuntimeNotify,
  getSessionRuntime,
  getSessionRuntimeEpoch,
  getSessionRuntimeEpochForKey,
  getExecutingListRuntimeEpoch,
  hydrateSessionRuntimeRowsIfIdle,
  isSessionRuntimeLive,
  isSessionRuntimeStreamVisible,
  isLivePostStreamOpen,
  isTurnBusy,
  listLiveSessionRuntimeKeys,
  markSessionSending,
  markSessionStreamWireSource,
  mountSessionRuntime,
  noteSessionEvent,
  recoveryPhaseLabel,
  resetRuntimeStream,
  reviveTurnBusyIfLivePostOpen,
  reviveAllTurnBusyIfLivePostOpen,
  unsealUiTurnIfControlCanStop,
  rowsAlreadyStopSealedForTurn,
  rowsBaseForSend,
  subscribeSessionRuntime,
  subscribeSessionRuntimeForKey,
  subscribeExecutingListRuntime,
  updateSessionRuntimeRows,
} from '../src/react/lib/session-runtime-store.ts'
import { emptyStream } from '../src/react/lib/stream-state.ts'

describe('session-runtime-store notify coalescing', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('coalesces high-frequency ACTIVITY events per session', () => {
    const epochs = []
    const sk = 'agent:main:notify-coalesce'
    const unsub = subscribeSessionRuntimeForKey(sk, () => {
      epochs.push(getSessionRuntimeEpochForKey(sk))
    })
    dispatchSessionTurnEvent(sk, { type: 'ACTIVITY', kind: 'thinking', detail: 'a' })
    dispatchSessionTurnEvent(sk, { type: 'ACTIVITY', kind: 'thinking', detail: 'b' })
    dispatchSessionTurnEvent(sk, { type: 'ACTIVITY', kind: 'tools', detail: 'c' })
    expect(epochs).toHaveLength(0)
    vi.runAllTimers()
    expect(epochs).toHaveLength(1)
    unsub()
  })

  it('notifies immediately for turn lifecycle events', () => {
    const epochs = []
    const executingEpochs = []
    const unsub = subscribeSessionRuntime(() => {
      epochs.push(getSessionRuntimeEpoch())
    })
    const unsubExec = subscribeExecutingListRuntime(() => {
      executingEpochs.push(getExecutingListRuntimeEpoch())
    })
    const sk = 'agent:main:notify-immediate'
    dispatchSessionTurnEvent(sk, { type: 'SEND_STARTED' })
    expect(epochs).toHaveLength(1)
    expect(executingEpochs).toHaveLength(1)
    dispatchSessionTurnEvent(sk, { type: 'TURN_IDLE' })
    expect(epochs).toHaveLength(2)
    expect(executingEpochs).toHaveLength(2)
    unsub()
    unsubExec()
  })

  it('flushPendingSessionRuntimeNotify drains coalesced bump', () => {
    const epochs = []
    const unsub = subscribeSessionRuntime(() => {
      epochs.push(getSessionRuntimeEpoch())
    })
    bumpSessionRuntimeNotify()
    bumpSessionRuntimeNotify()
    expect(epochs).toHaveLength(0)
    flushPendingSessionRuntimeNotify()
    expect(epochs).toHaveLength(1)
    unsub()
  })

  it('notifies per-session subscribers without global epoch', () => {
    const globalEpochs = []
    const sessionEpochs = []
    const sk = 'agent:main:per-session'
    const unsubGlobal = subscribeSessionRuntime(() => {
      globalEpochs.push(getSessionRuntimeEpoch())
    })
    const unsubSession = subscribeSessionRuntimeForKey(sk, () => {
      sessionEpochs.push(getSessionRuntimeEpochForKey(sk))
    })
    dispatchSessionTurnEvent(sk, { type: 'ACTIVITY', kind: 'thinking', detail: 'a' })
    dispatchSessionTurnEvent(sk, { type: 'ACTIVITY', kind: 'thinking', detail: 'b' })
    expect(globalEpochs).toHaveLength(0)
    expect(sessionEpochs).toHaveLength(0)
    vi.runAllTimers()
    expect(globalEpochs).toHaveLength(0)
    expect(sessionEpochs).toHaveLength(1)
    unsubGlobal()
    unsubSession()
  })

  it('noteSessionEvent silent skips per-session notify', () => {
    const sk = 'agent:main:note-silent'
    const rt = getSessionRuntime(sk)
    const epochs = []
    const unsub = subscribeSessionRuntimeForKey(sk, () => {
      epochs.push(getSessionRuntimeEpochForKey(sk))
    })
    noteSessionEvent(sk, rt, { textPreview: 'bg delta', silent: true })
    vi.runAllTimers()
    expect(epochs).toHaveLength(0)
    expect(rt.lastVisibleTextPreview).toBe('bg delta')
    noteSessionEvent(sk, rt, { textPreview: 'fg delta' })
    vi.runAllTimers()
    expect(epochs).toHaveLength(1)
    unsub()
  })
})

describe('session-runtime-store', () => {
  it('does not revive busy when SEALING arrives after early RUN_FINISHED idle', () => {
    const sk = 'agent:main:early-idle-seal'
    dispatchSessionTurnEvent(sk, { type: 'SEND_STARTED' })
    dispatchSessionTurnEvent(sk, { type: 'RUN_LIVE', runId: 'run-1' })
    expect(isTurnBusy(getSessionRuntime(sk))).toBe(true)
    dispatchSessionTurnEvent(sk, { type: 'TURN_IDLE' })
    expect(getSessionRuntime(sk).turnPhase).toBe('idle')
    expect(isTurnBusy(getSessionRuntime(sk))).toBe(false)
    dispatchSessionTurnEvent(sk, { type: 'SEALING' })
    expect(getSessionRuntime(sk).turnPhase).toBe('idle')
    expect(isTurnBusy(getSessionRuntime(sk))).toBe(false)
  })

  it('ignores REATTACH after early uiTurnSettled while DB may still be running', () => {
    const sk = 'agent:main:early-idle-no-reattach'
    clearSessionRuntime(sk)
    dispatchSessionTurnEvent(sk, { type: 'SEND_STARTED' })
    dispatchSessionTurnEvent(sk, { type: 'RUN_LIVE', runId: 'run-settled' })
    dispatchSessionTurnEvent(sk, { type: 'TURN_IDLE' })
    expect(getSessionRuntime(sk).uiTurnSettled).toBe(true)
    dispatchSessionTurnEvent(sk, {
      type: 'REATTACH_STARTED',
      runId: 'run-settled',
    })
    expect(getSessionRuntime(sk).turnPhase).toBe('idle')
    expect(getSessionRuntime(sk).uiTurnSettled).toBe(true)
    expect(isTurnBusy(getSessionRuntime(sk))).toBe(false)
    dispatchSessionTurnEvent(sk, {
      type: 'REATTACH_LIVE',
      runId: 'run-settled',
    })
    expect(getSessionRuntime(sk).turnPhase).toBe('idle')
    expect(isTurnBusy(getSessionRuntime(sk))).toBe(false)
    clearSessionRuntime(sk)
  })

  it('still enters sealing from a live turn', () => {
    const sk = 'agent:main:seal-from-live'
    clearSessionRuntime(sk)
    dispatchSessionTurnEvent(sk, { type: 'RUN_LIVE', runId: 'run-2' })
    dispatchSessionTurnEvent(sk, { type: 'SEALING' })
    expect(getSessionRuntime(sk).turnPhase).toBe('sealing')
    expect(isTurnBusy(getSessionRuntime(sk))).toBe(true)
    clearSessionRuntime(sk)
  })

  it('preserves live POST wire marker across TURN_IDLE and can revive busy', () => {
    const sk = 'agent:main:live-wire-preserve'
    clearSessionRuntime(sk)
    dispatchSessionTurnEvent(sk, {
      type: 'RUN_LIVE',
      runId: 'run-wire',
      wireSource: 'run',
    })
    dispatchSessionTurnEvent(sk, { type: 'ACTIVITY', kind: 'tools', detail: '绘画' })
    expect(isLivePostStreamOpen(getSessionRuntime(sk))).toBe(true)
    dispatchSessionTurnEvent(sk, { type: 'TURN_IDLE' })
    expect(isTurnBusy(getSessionRuntime(sk))).toBe(false)
    expect(isLivePostStreamOpen(getSessionRuntime(sk))).toBe(true)
    // live wire 未关：勿 stamp settled，保留 activity（侧栏「绘画」）
    expect(getSessionRuntime(sk).uiTurnSettled).toBe(false)
    expect(getSessionRuntime(sk).activity.detail).toBe('绘画')
    expect(reviveTurnBusyIfLivePostOpen(sk)).toBe(true)
    expect(isTurnBusy(getSessionRuntime(sk))).toBe(true)
    expect(getSessionRuntime(sk).streamWireSource).toBe('run')
    markSessionStreamWireSource(sk, null)
    dispatchSessionTurnEvent(sk, { type: 'TURN_IDLE' })
    expect(isLivePostStreamOpen(getSessionRuntime(sk))).toBe(false)
    expect(reviveTurnBusyIfLivePostOpen(sk)).toBe(false)
    clearSessionRuntime(sk)
  })

  it('unsealUiTurnIfControlCanStop clears false settled without inventing AG-UI wire', () => {
    const sk = 'agent:main:v4-control-unseal'
    clearSessionRuntime(sk)
    dispatchSessionTurnEvent(sk, { type: 'RUN_LIVE', runId: 'run-x' })
    markSessionStreamWireSource(sk, null)
    dispatchSessionTurnEvent(sk, { type: 'TURN_IDLE' })
    expect(getSessionRuntime(sk).uiTurnSettled).toBe(true)
    expect(unsealUiTurnIfControlCanStop(sk)).toBe(true)
    expect(getSessionRuntime(sk).uiTurnSettled).toBe(false)
    expect(getSessionRuntime(sk).turnPhase).toBe('live')
    expect(isLivePostStreamOpen(getSessionRuntime(sk))).toBe(false)
    expect(unsealUiTurnIfControlCanStop(sk)).toBe(false)
    clearSessionRuntime(sk)
  })

  it('reviveAllTurnBusyIfLivePostOpen restores every idle live-wire session', () => {
    const a = 'agent:main:revive-all-a'
    const b = 'agent:main:revive-all-b'
    clearSessionRuntime(a)
    clearSessionRuntime(b)
    dispatchSessionTurnEvent(a, { type: 'RUN_LIVE', runId: 'ra', wireSource: 'run' })
    dispatchSessionTurnEvent(b, { type: 'RUN_LIVE', runId: 'rb', wireSource: 'run' })
    dispatchSessionTurnEvent(a, { type: 'TURN_IDLE' })
    dispatchSessionTurnEvent(b, { type: 'TURN_IDLE' })
    expect(reviveAllTurnBusyIfLivePostOpen()).toBe(2)
    expect(isTurnBusy(getSessionRuntime(a))).toBe(true)
    expect(isTurnBusy(getSessionRuntime(b))).toBe(true)
    clearSessionRuntime(a)
    clearSessionRuntime(b)
  })

  it('keeps rows and stream on the same session entry', () => {
    const sk = 'agent:main:test-a'
    const streamRef = { current: emptyStream() }
    dispatchSessionTurnEvent(sk, { type: 'SEND_STARTED' })
    commitActiveSessionRuntime(sk, {
      rows: [{ role: 'user', text: '哈哈哈', timestamp: 1 }],
      stream: streamRef.current,
      seenRunIds: [],
      activeChatRunId: null,
    })
    mountSessionRuntime(sk, {
      streamRef,
      seenRunIdsRef: { current: new Set() },
      activeChatRunIdRef: { current: null },
    })
    expect(getSessionRuntime(sk).rows).toHaveLength(1)
    expect(getSessionRuntime(sk).rows[0].text).toBe('哈哈哈')
    expect(isSessionRuntimeLive(getSessionRuntime(sk))).toBe(true)
  })

  it('updates rows in background without losing user message', () => {
    const sk = 'agent:main:test-b'
    const rt = getSessionRuntime(sk)
    rt.rows = [{ role: 'user', text: 'hi', timestamp: 1 }]
    dispatchSessionTurnEvent(sk, { type: 'SEND_STARTED' })
    updateSessionRuntimeRows(sk, (r) => [
      ...r,
      { role: 'assistant', text: 'partial', timestamp: 2 },
    ])
    expect(getSessionRuntime(sk).rows).toHaveLength(2)
    resetRuntimeStream(rt)
    expect(rt.stream.turn).toBeDefined()
  })

  it('rowsBaseForSend prefers visible history when runtime is empty', () => {
    const visible = [
      { role: 'user', text: 'old', timestamp: 1 },
      { role: 'assistant', text: 'reply', timestamp: 2 },
    ]
    expect(rowsBaseForSend([], visible)).toEqual(visible)
    expect(rowsBaseForSend([{ role: 'user', text: 'only new', timestamp: 3 }], visible)).toEqual(visible)
  })

  it('rowsAlreadyStopSealedForTurn scopes to current user turn only', () => {
    const priorStop = [
      { role: 'user', text: 'first', timestamp: 1 },
      { role: 'assistant', text: 'partial', timestamp: 2 },
      { role: 'system', text: '生成已停止', timestamp: 3 },
      { role: 'user', text: 'second', timestamp: 4 },
    ]
    expect(rowsAlreadyStopSealedForTurn(priorStop)).toBe(false)

    const currentStop = [
      ...priorStop,
      { role: 'assistant', text: 'more partial', timestamp: 5 },
      { role: 'system', text: '生成已停止', timestamp: 6 },
    ]
    expect(rowsAlreadyStopSealedForTurn(currentStop)).toBe(true)
  })

  it('hydrateSessionRuntimeRowsIfIdle copies loaded transcript', () => {
    const sk = 'agent:main:test-hydrate'
    const loaded = [
      { role: 'user', text: 'from api', timestamp: 1 },
      { role: 'assistant', text: 'stored', timestamp: 2 },
    ]
    hydrateSessionRuntimeRowsIfIdle(sk, loaded)
    expect(getSessionRuntime(sk).rows).toEqual(loaded)
    hydrateSessionRuntimeRowsIfIdle(sk, [{ role: 'user', text: 'from api', timestamp: 1 }])
    expect(getSessionRuntime(sk).rows).toEqual(loaded)
  })

  it('listLiveSessionRuntimeKeys includes background sending sessions', () => {
    const sk = 'agent:main:test-live-list'
    dispatchSessionTurnEvent(sk, { type: 'SEND_STARTED' })
    expect(listLiveSessionRuntimeKeys()).toContain(sk)
    dispatchSessionTurnEvent(sk, { type: 'TURN_IDLE' })
    expect(listLiveSessionRuntimeKeys()).not.toContain(sk)
  })

  it('markSessionSending(false) clears sidebar preview fields', () => {
    const sk = 'agent:main:test-clear-preview'
    const rt = getSessionRuntime(sk)
    noteSessionEvent(sk, rt, { textPreview: 'partial', toolPreview: 'web_search' })
    markSessionSending(sk, true)
    expect(rt.lastVisibleTextPreview).toBe('partial')
    expect(rt.lastToolPreview).toBe('web_search')
    markSessionSending(sk, false)
    expect(rt.lastVisibleTextPreview).toBe('')
    expect(rt.lastToolPreview).toBe('')
  })

  it('isSessionRuntimeStreamVisible reads per-session stream not global ref', () => {
    const running = 'agent:main:test-stream-visible-running'
    const fresh = 'agent:main:test-stream-visible-fresh'
    const rtRun = getSessionRuntime(running)
    rtRun.stream.turn.openText = 'still streaming'
    expect(isSessionRuntimeStreamVisible(running)).toBe(true)
    expect(isSessionRuntimeStreamVisible(fresh)).toBe(false)
  })

  it('mountSessionRuntime does not inherit stale turn timing when runtime is not busy', () => {
    const sk = 'agent:main:test-mount-idle'
    const rt = getSessionRuntime(sk)
    const streamRef = { current: emptyStream() }
    const turnStartTsRef = { current: 12345 }
    mountSessionRuntime(sk, {
      streamRef,
      seenRunIdsRef: { current: new Set() },
      activeChatRunIdRef: { current: null },
      turnStartTsRef,
    })
    expect(turnStartTsRef.current).toBe(null)
    expect(streamRef.current).toBe(rt.stream)
  })

  it('commit keeps runtime turn timing when snapshot is stale', () => {
    const sk = 'agent:main:test-commit-sending'
    dispatchSessionTurnEvent(sk, { type: 'SEND_STARTED', turnStartTs: 2222 })
    commitActiveSessionRuntime(sk, {
      rows: [],
      stream: emptyStream(),
      seenRunIds: [],
      activeChatRunId: null,
    })
    expect(isTurnBusy(getSessionRuntime(sk))).toBe(true)
    expect(getSessionRuntime(sk).turnStartTs).toBe(2222)
    dispatchSessionTurnEvent(sk, { type: 'TURN_IDLE' })
    commitActiveSessionRuntime(sk, {
      rows: [],
      stream: emptyStream(),
      seenRunIds: [],
      activeChatRunId: null,
    })
    expect(getSessionRuntime(sk).turnStartTs).toBe(null)
  })

  it('mountSessionRuntime restores busy turn timing without legacy turnStartTs refs', () => {
    const skA = 'agent:main:test-timing-a'
    const skB = 'agent:main:test-timing-b'
    const streamRef = { current: emptyStream() }

    dispatchSessionTurnEvent(skA, { type: 'SEND_STARTED', turnStartTs: 1111 })

    mountSessionRuntime(skB, {
      streamRef: { current: emptyStream() },
      seenRunIdsRef: { current: new Set() },
      activeChatRunIdRef: { current: null },
    })

    const turnStartTsRef = { current: null }
    const liveTurnTimingSessionKeyRef = { current: '' }
    mountSessionRuntime(skA, {
      streamRef,
      seenRunIdsRef: { current: new Set() },
      activeChatRunIdRef: { current: null },
      turnStartTsRef,
      liveTurnTimingSessionKeyRef,
    })
    expect(isTurnBusy(getSessionRuntime(skA))).toBe(true)
    expect(turnStartTsRef.current).toBe(1111)
    expect(liveTurnTimingSessionKeyRef.current).toBe(skA)
  })
})

describe('deriveSessionRecoveryPhase', () => {
  it('does not treat stale running runStatus after local clear as unattached', () => {
    expect(
      deriveSessionRecoveryPhase({
        runStatus: 'running',
        turnPhase: 'stopped',
      }),
    ).toBe('idle')
  })

  it('returns running_unattached when db running and turn is idle without snapshot', () => {
    expect(
      deriveSessionRecoveryPhase({
        runStatus: 'running',
        turnPhase: 'idle',
        snapshotAvailable: false,
      }),
    ).toBe('running_unattached')
  })

  it('returns live_attached when streaming', () => {
    expect(
      deriveSessionRecoveryPhase({
        runStatus: 'running',
        turnPhase: 'live',
      }),
    ).toBe('live_attached')
  })
})

describe('recoveryPhaseLabel', () => {
  it('returns user-facing copy for recovery phases', () => {
    expect(recoveryPhaseLabel('running_unattached')).toContain('恢复')
    expect(recoveryPhaseLabel('attaching')).toContain('恢复')
    expect(recoveryPhaseLabel('idle')).toBeNull()
    expect(recoveryPhaseLabel('completed')).toBeNull()
  })

  it('does not treat in-flight send as completed recovery', () => {
    expect(
      deriveSessionRecoveryPhase({
        runStatus: 'idle',
        turnPhase: 'outbound',
      }),
    ).toBe('live_attached')
    expect(
      recoveryPhaseLabel(
        deriveSessionRecoveryPhase({
          runStatus: 'idle',
          turnPhase: 'outbound',
        }),
      ),
    ).toBeNull()
  })
})
