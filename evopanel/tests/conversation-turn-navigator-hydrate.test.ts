import { describe, expect, it } from 'vitest'
import {
  CONVERSATION_TURN_NAVIGATOR_MIN_WIDTH_PX,
  resolveConversationTurnNavigatorHydrationRetryDelayMs,
  shouldHydrateConversationTurnNavigatorDirectory,
} from '../src/zcode-ui/v4/conversationTurnNavigatorHelpers.ts'

describe('shouldHydrateConversationTurnNavigatorDirectory', () => {
  const base = {
    canLoadOlder: true,
    hasLoadHandler: true,
    loadingOlder: false,
    containerWidthPx: 400,
  }

  it('matches ZCode: narrow pane without ignoreMinWidth does not hydrate', () => {
    expect(shouldHydrateConversationTurnNavigatorDirectory(base)).toBe(false)
    expect(
      shouldHydrateConversationTurnNavigatorDirectory({
        ...base,
        containerWidthPx: CONVERSATION_TURN_NAVIGATOR_MIN_WIDTH_PX,
      }),
    ).toBe(true)
  })

  it('EvoFlow ignoreMinWidth: hydrate tip window even when pane <864', () => {
    expect(
      shouldHydrateConversationTurnNavigatorDirectory({
        ...base,
        ignoreMinWidth: true,
      }),
    ).toBe(true)
  })

  it('still respects canLoadOlder / loadingOlder / handler', () => {
    expect(
      shouldHydrateConversationTurnNavigatorDirectory({
        ...base,
        ignoreMinWidth: true,
        canLoadOlder: false,
      }),
    ).toBe(false)
    expect(
      shouldHydrateConversationTurnNavigatorDirectory({
        ...base,
        ignoreMinWidth: true,
        loadingOlder: true,
      }),
    ).toBe(false)
    expect(
      shouldHydrateConversationTurnNavigatorDirectory({
        ...base,
        ignoreMinWidth: true,
        hasLoadHandler: false,
      }),
    ).toBe(false)
  })
})

describe('resolveConversationTurnNavigatorHydrationRetryDelayMs', () => {
  it('keeps ZCode first two delays then extends for tip-stuck', () => {
    expect(resolveConversationTurnNavigatorHydrationRetryDelayMs(1)).toBe(250)
    expect(resolveConversationTurnNavigatorHydrationRetryDelayMs(2)).toBe(1000)
    expect(resolveConversationTurnNavigatorHydrationRetryDelayMs(3)).toBe(2000)
    expect(resolveConversationTurnNavigatorHydrationRetryDelayMs(4)).toBe(5000)
    expect(resolveConversationTurnNavigatorHydrationRetryDelayMs(5)).toBe(8000)
    expect(resolveConversationTurnNavigatorHydrationRetryDelayMs(8)).toBe(8000)
    expect(resolveConversationTurnNavigatorHydrationRetryDelayMs(9)).toBe(null)
  })
})
