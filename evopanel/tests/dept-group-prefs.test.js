import { beforeEach, describe, expect, it, vi } from 'vitest'

const panelState = {
  deptGroupAutoHeadCatch: undefined,
}

vi.mock('../src/lib/panel-settings.js', () => ({
  getPanelSetting: (key, fallback) => {
    if (key === 'deptGroupAutoHeadCatch' && panelState.deptGroupAutoHeadCatch !== undefined) {
      return panelState.deptGroupAutoHeadCatch
    }
    return fallback
  },
  patchPanelSettings: async (patch) => {
    if (patch && typeof patch.deptGroupAutoHeadCatch === 'boolean') {
      panelState.deptGroupAutoHeadCatch = patch.deptGroupAutoHeadCatch
    }
    return { deptGroupAutoHeadCatch: panelState.deptGroupAutoHeadCatch }
  },
}))

const {
  DEFAULT_DEPT_GROUP_WAKE_PREFS,
  loadDeptGroupWakePrefs,
  saveDeptGroupWakePrefs,
  subscribeDeptGroupWakePrefs,
} = await import('../src/react/lib/dept-group-prefs.ts')

describe('dept-group-prefs', () => {
  beforeEach(() => {
    localStorage.clear()
    panelState.deptGroupAutoHeadCatch = undefined
  })

  it('defaults autoHeadCatch on', () => {
    expect(loadDeptGroupWakePrefs()).toEqual(DEFAULT_DEPT_GROUP_WAKE_PREFS)
  })

  it('persists patches to panel settings and notifies subscribers', async () => {
    const seen = []
    const unsub = subscribeDeptGroupWakePrefs((p) => seen.push(p))
    const next = saveDeptGroupWakePrefs({ autoHeadCatch: false })
    expect(next).toEqual({ autoHeadCatch: false })
    expect(loadDeptGroupWakePrefs()).toEqual(next)
    expect(panelState.deptGroupAutoHeadCatch).toBe(false)
    expect(seen.at(-1)).toEqual(next)
    unsub()
  })

  it('prefers panel settings over localStorage when both exist', () => {
    localStorage.setItem(
      'evoflow.deptGroup.wakePrefs.v1',
      JSON.stringify({ autoHeadCatch: true }),
    )
    panelState.deptGroupAutoHeadCatch = false
    expect(loadDeptGroupWakePrefs()).toEqual({ autoHeadCatch: false })
  })

  it('migrates localStorage off into panel when panel has no value yet', () => {
    localStorage.setItem(
      'evoflow.deptGroup.wakePrefs.v1',
      JSON.stringify({ autoHeadCatch: false }),
    )
    expect(loadDeptGroupWakePrefs()).toEqual({ autoHeadCatch: false })
    expect(panelState.deptGroupAutoHeadCatch).toBe(false)
  })
})
