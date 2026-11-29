import { describe, it, expect } from 'vitest'
import {
  unwrapSpokenReplyJson,
  formatBodyText,
  stripInlineToolXml,
} from '../src/react/components/HomeDeptGroupChat.tsx'

describe('dept group formatBodyText / spoken JSON', () => {
  it('unwrapSpokenReplyJson keeps plain text', () => {
    expect(unwrapSpokenReplyJson('普通回复')).toBe('普通回复')
    expect(unwrapSpokenReplyJson('')).toBe('')
  })

  it('unwrapSpokenReplyJson extracts say from heard/say/gap/avoid object', () => {
    const raw = JSON.stringify({
      heard: '哈哈哈',
      say: '咱们刚聊到知识库里不少AI相关术语，像CLI、API这些，要是有想了解的，随时说哈',
      gap: '',
      avoid: '',
    })
    expect(unwrapSpokenReplyJson(raw)).toBe(
      '咱们刚聊到知识库里不少AI相关术语，像CLI、API这些，要是有想了解的，随时说哈',
    )
  })

  it('formatBodyText peels fenced spoken JSON to say only', () => {
    const fenced = '```json\n{"heard":"hi","say":"你好呀","gap":"","avoid":""}\n```'
    expect(formatBodyText(fenced)).toBe('你好呀')
  })

  it('formatBodyText does not swallow unrelated JSON with say field', () => {
    const other = JSON.stringify({ say: 'x', tool: 'bash', id: 1 })
    expect(formatBodyText(other)).toContain('tool')
  })

  it('strips <platform>/<bash>/<read> tool shells from dept bubbles', () => {
    const raw = [
      '明白了。这次保住火锅模板整套，换内容物，人不动。',
      '',
      '<platform">',
      '<action>agents.update</action>',
      '<title>写入生图前必须确认</title>',
      '<argsjson>{"agentcode":"manju-director"}</argsjson>',
      '</platform>',
      '<bash">',
      '<command>ls -la</command>',
      '</bash>',
      '<read">',
      '<path>C:/tmp/a.txt</path>',
      '</read>',
      '',
      '我这就铺开。',
    ].join('\n')
    const out = formatBodyText(raw)
    expect(out).toContain('保住火锅模板')
    expect(out).toContain('我这就铺开')
    expect(out).not.toMatch(/platform|argsjson|agents\.update|<bash|command>|ls -la/i)
    expect(stripInlineToolXml(raw)).not.toContain('argsjson')
  })
})
