import { describe, it, expect, beforeEach } from 'vitest'
import {
  clearBrowserDriveLock,
  isBrowserDriveLocked,
  markBrowserDriveActive,
  shouldDeferForceExpandForBrowserDrive,
} from '../src/lib/right-stage/browser-drive-lock.js'
import { rightStageStore } from '../src/lib/right-stage/right-stage-store.js'

describe('browser-drive-lock', () => {
  beforeEach(() => {
    clearBrowserDriveLock('test')
    rightStageStore.importSessionMemory(null, { collapsedWhenNoMemory: true })
  })

  it('marks and expires drive lock', () => {
    expect(isBrowserDriveLocked()).toBe(false)
    markBrowserDriveActive('unit', 60_000)
    expect(isBrowserDriveLocked()).toBe(true)
    clearBrowserDriveLock('done')
    expect(isBrowserDriveLocked()).toBe(false)
  })

  it('defers employeeProcess / shell-page while locked; not browser', () => {
    markBrowserDriveActive('unit', 60_000)
    expect(shouldDeferForceExpandForBrowserDrive('employeeProcess')).toBe(true)
    expect(shouldDeferForceExpandForBrowserDrive('shell-page')).toBe(true)
    expect(shouldDeferForceExpandForBrowserDrive('browser')).toBe(false)
  })

  it('employeeProcess forceExpand does not steal activeKey from browser while locked', () => {
    rightStageStore.show({
      kind: 'browser',
      id: 'primary',
      title: '浏览器',
      forceExpand: true,
    })
    expect(rightStageStore.getSnapshot().activeKey).toBe('browser:primary')

    markBrowserDriveActive('agent-drive', 60_000)
    rightStageStore.show({
      kind: 'employeeProcess',
      id: 'process:live:sales-bot',
      title: '销售',
      data: { agentCode: 'sales-bot' },
      forceExpand: true,
    })

    const snap = rightStageStore.getSnapshot()
    expect(snap.activeKey).toBe('browser:primary')
    expect(
      snap.tabs.some(
        (t) => t.kind === 'employeeProcess' && t.data?.agentCode === 'sales-bot',
      ),
    ).toBe(true)
  })

  it('without lock, employeeProcess forceExpand still steals (legacy)', () => {
    rightStageStore.show({
      kind: 'browser',
      id: 'primary',
      title: '浏览器',
      forceExpand: true,
    })
    clearBrowserDriveLock('no-lock')
    rightStageStore.show({
      kind: 'employeeProcess',
      id: 'process:live:sales-bot',
      title: '销售',
      data: { agentCode: 'sales-bot' },
      forceExpand: true,
    })
    expect(rightStageStore.getSnapshot().activeKey).toContain('employeeProcess')
  })
})
