import { describe, expect, it } from 'vitest'
import {
  assetsCenterHref,
  effectiveAssetQuickEntity,
  pickAssetQuickEntity,
} from '../src/react/lib/asset-quick-entity.ts'

describe('pickAssetQuickEntity', () => {
  it('uses full employee entity', () => {
    expect(
      pickAssetQuickEntity({
        entityType: 'employee',
        entityId: 'presales-reception',
      }),
    ).toEqual({ entityType: 'employee', entityId: 'presales-reception' })
  })

  it('stays pending when employee type is set but code missing', () => {
    expect(pickAssetQuickEntity({ entityType: 'employee', entityId: null })).toBe(
      'pending',
    )
    expect(pickAssetQuickEntity({ entityType: 'employee', entityId: '' })).toBe(
      'pending',
    )
  })

  it('returns null when nothing specified (caller may fall back to user)', () => {
    expect(pickAssetQuickEntity({})).toBe(null)
    expect(pickAssetQuickEntity({ entityType: null, entityId: null })).toBe(null)
  })
})

describe('effectiveAssetQuickEntity / assetsCenterHref', () => {
  it('prefers props over stale resolved user entity', () => {
    const eff = effectiveAssetQuickEntity({
      entityType: 'employee',
      entityId: 'presales-reception',
      resolved: { entityType: 'user', entityId: 'user' },
    })
    expect(eff).toEqual({
      entityType: 'employee',
      entityId: 'presales-reception',
    })
    expect(assetsCenterHref(eff || undefined)).toBe(
      '#/assets?entityType=employee&entityId=presales-reception',
    )
  })

  it('does not deep-link to user while employee code is pending', () => {
    expect(
      effectiveAssetQuickEntity({
        entityType: 'employee',
        entityId: '',
        resolved: { entityType: 'user', entityId: 'user' },
      }),
    ).toBe(null)
    expect(assetsCenterHref()).toBe('#/assets')
  })
})
