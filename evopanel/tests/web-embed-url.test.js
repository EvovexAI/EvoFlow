import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  formatWebEmbedDisplayUrl,
  isLocalFileUrl,
  localUrlToFsPath,
  normalizeWebEmbedUserUrl,
  resolveWebEmbedSrc,
} from '../src/react/right-stage/web-embed-url.ts'

const here = dirname(fileURLToPath(import.meta.url))

describe('web-embed-url', () => {
  it('detects local file URLs and paths', () => {
    expect(isLocalFileUrl('file:///D:/dev/a.html')).toBe(true)
    expect(isLocalFileUrl('D:\\dev\\a.html')).toBe(true)
    expect(isLocalFileUrl('/tmp/a.html')).toBe(true)
    expect(isLocalFileUrl('https://example.com')).toBe(false)
  })

  it('preserves file:// in normalizeWebEmbedUserUrl', () => {
    expect(normalizeWebEmbedUserUrl('file:///D:/docs/a.html')).toBe('file:///D:/docs/a.html')
    expect(normalizeWebEmbedUserUrl('D:\\docs\\a.html')).toBe('file:///D:/docs/a.html')
    expect(normalizeWebEmbedUserUrl('example.com/x')).toBe('https://example.com/x')
  })

  it('maps file:// to filesystem path', () => {
    const p = localUrlToFsPath('file:///D:/dev/github/EvoFlow/docs/a.html')
    expect(p.replace(/\\/g, '/').toLowerCase()).toBe('d:/dev/github/evoflow/docs/a.html')
  })

  it('formats local display paths', () => {
    expect(formatWebEmbedDisplayUrl('file:///D:/a/b.html').toLowerCase()).toContain('d:/a/b.html')
  })

  it('marks local files blocked without convertFileSrc', async () => {
    const r = await resolveWebEmbedSrc('file:///D:/a.html', { convertFileSrc: null })
    expect(r.localBlocked).toBe(true)
    expect(r.src).toBe('')
  })

  it('uses srcDoc for HTML via convertFileSrc + fetch', async () => {
    const convert = (path) => `https://asset.localhost/${encodeURIComponent(path)}`
    const prevFetch = globalThis.fetch
    globalThis.fetch = async () =>
      new Response('<html><head></head><body>hi</body></html>', { status: 200 })
    try {
      const r = await resolveWebEmbedSrc('file:///D:/docs/outline.html', { convertFileSrc: convert })
      expect(r.localBlocked).toBeFalsy()
      expect(r.srcDoc).toContain('hi')
      expect(r.srcDoc).toMatch(/<base\s/i)
    } finally {
      globalThis.fetch = prevFetch
    }
  })

  it('WebEmbedKind keeps http(s) iframes when body is still empty on load', () => {
    // 回归：127.0.0.1:8765 侧栏空白 —— onLoad 空 body 误判 X-Frame 后拆掉 iframe。
    const src = readFileSync(
      resolve(here, '../src/react/right-stage/kinds/WebEmbedKind.tsx'),
      'utf8',
    )
    expect(src).toContain('about:blank')
    expect(src).toContain("if (/^https?:\\/\\//i.test(srcHint)")
    const guard = src.indexOf("if (/^https?:\\/\\//i.test(srcHint)")
    const blocked = src.indexOf('setBlocked(true)', guard)
    expect(guard).toBeGreaterThan(0)
    expect(blocked).toBeGreaterThan(guard)
  })
})
