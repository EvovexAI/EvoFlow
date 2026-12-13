import { describe, expect, it } from 'vitest'
import {
  DEFAULT_UI_EXTENSION_SANDBOX,
  resolveUiExtensionSandbox,
  sandboxTokensToAttr,
} from '../src/lib/ui-extension-sandbox.js'

describe('resolveUiExtensionSandbox', () => {
  it('defaults without allow-popups', () => {
    const tokens = resolveUiExtensionSandbox({})
    expect(tokens).toEqual([...DEFAULT_UI_EXTENSION_SANDBOX])
    expect(tokens).not.toContain('allow-popups')
    expect(tokens).not.toContain('allow-popups-to-escape-sandbox')
  })

  it('strips allow-popups from stored sandbox unless opted in', () => {
    const tokens = resolveUiExtensionSandbox({
      ui: {
        sandbox: ['allow-scripts', 'allow-same-origin', 'allow-popups', 'allow-popups-to-escape-sandbox'],
      },
    })
    expect(tokens).not.toContain('allow-popups')
    expect(tokens).not.toContain('allow-popups-to-escape-sandbox')
    expect(tokens).toContain('allow-scripts')
  })

  it('keeps allow-popups when ui.allow_popups is true', () => {
    const tokens = resolveUiExtensionSandbox({
      ui: {
        allow_popups: true,
        sandbox: ['allow-scripts', 'allow-same-origin'],
      },
    })
    expect(tokens).toContain('allow-popups')
    expect(tokens).not.toContain('allow-popups-to-escape-sandbox')
  })

  it('sandboxTokensToAttr joins tokens', () => {
    expect(sandboxTokensToAttr(['allow-scripts', 'allow-forms'])).toBe(
      'allow-scripts allow-forms',
    )
  })
})
