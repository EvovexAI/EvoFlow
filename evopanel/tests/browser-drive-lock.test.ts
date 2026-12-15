import { beforeEach, describe, expect, it } from 'vitest'
import {
  clearBrowserDriveLock,
  isBrowserDriveLocked,
  markBrowserDriveActive,
  shouldBlockRightStageStealForBrowserDrive,
  shouldDeferForceExpandForBrowserDrive,
} from '../src/lib/right-stage/browser-drive-lock.js'
import { rightStageStore } from '../src/lib/right-stage/right-stage-store.js'

describe('browser-drive-lock', () => {
  beforeEach(() => {
    clearBrowserDriveLock('test')
    rightStageStore.importSessionMemory(null, { collapsedWhenNoMemory: true })
  })

  it('marks lock active for ttl', () => {
    expect(isBrowserDriveLocked()).toBe(false)
    markBrowserDriveActive('unit', 30_000)
    expect(isBrowserDriveLocked()).toBe(true)
  })

  it('defers employeeProcess / shell-page / file under lock', () => {
    markBrowserDriveActive('unit')
    expect(shouldBlockRightStageStealForBrowserDrive('employeeProcess')).toBe(true)
    expect(shouldDeferForceExpandForBrowserDrive('shell-page')).toBe(true)
    expect(shouldBlockRightStageStealForBrowserDrive('file')).toBe(true)
    expect(shouldBlockRightStageStealForBrowserDrive('browser')).toBe(false)
  })

  it('store.show: employeeProcess forceExpand does not steal active browser tab', () => {
    rightStageStore.show({
      kind: 'browser',
      id: 'primary',
      title: '浏览器',
      forceExpand: true,
      openedBy: 'user',
    })
    expect(rightStageStore.getSnapshot().activeKey).toBe('browser:primary')

    markBrowserDriveActive('agent-drive')

    rightStageStore.show({
      kind: 'employeeProcess',
      id: 'process:live:sales-bot',
      title: '销售',
      forceExpand: true,
      data: { agentCode: 'sales-bot' },
      openedBy: 'agent:main',
    })

    const snap = rightStageStore.getSnapshot()
    expect(snap.activeKey).toBe('browser:primary')
    expect(
      snap.tabs.some(
        (t) => t.kind === 'employeeProcess' && t.data?.agentCode === 'sales-bot',
      ),
    ).toBe(true)
  })

  it('without lock, employeeProcess forceExpand can take active', () => {
    rightStageStore.show({
      kind: 'browser',
      id: 'primary',
      title: '浏览器',
      forceExpand: true,
    })
    clearBrowserDriveLock('test')
    rightStageStore.show({
      kind: 'employeeProcess',
      id: 'process:live:sales-bot',
      title: '销售',
      forceExpand: true,
      data: { agentCode: 'sales-bot' },
    })
    expect(rightStageStore.getSnapshot().activeKey).toBe(
      'employeeProcess:process:live:sales-bot',
    )
  })

  it('blocks steal even when pinAlive is false (no user pin)', () => {
    // closeAllTabs clears pin; show without forceExpand activates via !pinAlive
    // but does NOT set userPinnedActiveKey — old defer-only fix still stole here.
    rightStageStore.closeAllTabs()
    rightStageStore.show({
      kind: 'browser',
      id: 'primary',
      title: '浏览器',
      forceExpand: false,
    })
    expect(rightStageStore.getSnapshot().activeKey).toBe('browser:primary')

    markBrowserDriveActive('no-pin')
    rightStageStore.show({
      kind: 'employeeProcess',
      id: 'process:live:sales-bot',
      title: '销售',
      forceExpand: true,
      data: { agentCode: 'sales-bot' },
    })
    expect(rightStageStore.getSnapshot().activeKey).toBe('browser:primary')
  })

  it('applyRemote update+expand cannot steal under lock', () => {
    rightStageStore.show({
      kind: 'browser',
      id: 'primary',
      title: '浏览器',
      forceExpand: true,
    })
    rightStageStore.show({
      kind: 'employeeProcess',
      id: 'process:live:sales-bot',
      title: '销售',
      forceExpand: false,
      data: { agentCode: 'sales-bot' },
    })
    expect(rightStageStore.getSnapshot().activeKey).toBe('browser:primary')

    markBrowserDriveActive('applyRemote')
    rightStageStore.applyRemote({
      action: 'update',
      surface: {
        kind: 'employeeProcess',
        id: 'process:live:sales-bot',
        title: '销售·更新',
        layout: 'wide',
        expand: true,
        data: { agentCode: 'sales-bot', busy: true },
      },
    })
    expect(rightStageStore.getSnapshot().activeKey).toBe('browser:primary')
  })
})
