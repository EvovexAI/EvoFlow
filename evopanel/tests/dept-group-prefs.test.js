import { beforeEach, describe, expect, it } from 'vitest'
import {
  DEFAULT_DEPT_GROUP_WAKE_PREFS,
  loadDeptGroupWakePrefs,
  saveDeptGroupWakePrefs,
  subscribeDeptGroupWakePrefs,
} from '../src/react/lib/dept-group-prefs.ts'

describe('dept-group-prefs', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('defaults autoHeadCatch on', () => {
    expect(loadDeptGroupWakePrefs()).toEqual(DEFAULT_DEPT_GROUP_WAKE_PREFS)
  })

  it('persists patches and notifies subscribers', () => {
    const seen = []
    const unsub = subscribeDeptGroupWakePrefs((p) => seen.push(p))
    const next = saveDeptGroupWakePrefs({ autoHeadCatch: false })
    expect(next).toEqual({ autoHeadCatch: false })
    expect(loadDeptGroupWakePrefs()).toEqual(next)
    expect(seen.at(-1)).toEqual(next)
    unsub()
  })
})
