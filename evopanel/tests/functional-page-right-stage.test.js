import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  filterTabsForFunctionalPage,
  isFunctionalPageRightStageKind,
  resolveFunctionalPageActiveKey,
} from '../src/lib/right-stage/functional-page-right-stage.ts'

const here = dirname(fileURLToPath(import.meta.url))
const GLOBAL_RS_HOST = resolve(here, '../src/react/right-stage/GlobalRightStageHost.tsx')

describe('functional page right-stage filter', () => {
  it('allows xiaomi / browser / employeeProcess on functional pages', () => {
    expect(isFunctionalPageRightStageKind('xiaomi')).toBe(true)
    expect(isFunctionalPageRightStageKind('browser')).toBe(true)
    expect(isFunctionalPageRightStageKind('employeeProcess')).toBe(true)
    expect(isFunctionalPageRightStageKind('collab-workflow')).toBe(false)
    expect(isFunctionalPageRightStageKind('file')).toBe(false)
    expect(isFunctionalPageRightStageKind('web-embed')).toBe(false)
    expect(isFunctionalPageRightStageKind('shell-page')).toBe(false)
  })

  it('strips chat-only tabs so knowledge/workflow pages do not inherit them', () => {
    const tabs = [
      { id: 'global', kind: 'xiaomi', title: '小V', data: {} },
      { id: 'process:live:a', kind: 'employeeProcess', title: '研发', data: {} },
      { id: 'primary', kind: 'collab-workflow', title: '工作流', data: {} },
      { id: 'a.txt', kind: 'file', title: 'a.txt', data: {} },
    ]
    const visible = filterTabsForFunctionalPage(tabs)
    expect(visible.map((t) => t.kind)).toEqual(['xiaomi', 'employeeProcess'])
  })

  it('resolveFunctionalPageActiveKey falls back when active is a chat tab', () => {
    const tabs = [
      { id: 'global', kind: 'xiaomi', title: '小V', data: {} },
      { id: 'wf', kind: 'collab-workflow', title: '流', data: {} },
    ]
    expect(resolveFunctionalPageActiveKey(tabs, 'collab-workflow:wf')).toBe('xiaomi:global')
    expect(resolveFunctionalPageActiveKey(tabs, 'xiaomi:global')).toBe('xiaomi:global')
    expect(resolveFunctionalPageActiveKey(tabs.slice(1), 'collab-workflow:wf')).toBe(null)
  })
})

describe('功能页 GlobalRightStageHost 拖宽接线', () => {
  const src = readFileSync(GLOBAL_RS_HOST, 'utf8')

  it('挂了 PanelResizeHandle + useDragResize（与对话右栏同能力）', () => {
    expect(src).toContain('PanelResizeHandle')
    expect(src).toContain('useDragResize')
    expect(src).toContain('applyGlobalRightStageWidthPx')
    expect(src).toContain("label=\"拖动调整右侧面板宽度\"")
  })
})

describe('知识库 hub 在右栏打开时按可用宽塌缩', () => {
  const css = readFileSync(
    resolve(here, '../src/pages/knowledge-owned.css'),
    'utf8',
  )

  it('hub 使用 container query，且 is-global-rs-open 强制单栏', () => {
    expect(css).toContain('container-name: ko-hub')
    expect(css).toContain('@container ko-hub (max-width: 1000px)')
    expect(css).toContain('#main-col.is-global-rs-open .ko-hub__grid')
    expect(css).toContain('repeat(auto-fit, minmax(148px, 1fr))')
  })
})
