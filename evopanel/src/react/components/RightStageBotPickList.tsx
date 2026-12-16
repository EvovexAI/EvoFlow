/**
 * 右栏「选择 BOT」：可搜索 + 按部门分组，对齐左侧 BOT 花名册交互。
 * 只展示传入的活跃花名册（与侧栏同源），避免部门名册成员数膨胀。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { compareEmployeeRoster } from '../lib/session-list/employee-group-order-storage.js'
import { EmployeeStageAvatar } from './EmployeeStageAvatar.js'
import type { RightStageEmployeeChatOption } from './RightStagePanel.js'

type BotRow = {
  agent_code: string
  title: string
  sub: string
  department: string
}

type DeptGroup = {
  key: string
  name: string
  bots: BotRow[]
}

function normalizeTitle(role: RightStageEmployeeChatOption): string {
  return (
    String(role.agent_name || '').trim() ||
    String(role.role_name || '').trim() ||
    String(role.agent_code || '').trim()
  )
}

function toRows(roles: RightStageEmployeeChatOption[]): BotRow[] {
  const out: BotRow[] = []
  const seen = new Set<string>()
  const sorted = [...roles].sort(compareEmployeeRoster)
  for (const role of sorted) {
    const code = String(role.agent_code || '').trim()
    if (!code) continue
    const lc = code.toLowerCase()
    if (seen.has(lc)) continue
    seen.add(lc)
    const title = normalizeTitle(role)
    const roleName = String(role.role_name || '').trim()
    out.push({
      agent_code: code,
      title,
      sub: roleName && roleName !== title ? roleName : '',
      department: String(role.department || '').trim(),
    })
  }
  return out
}

function groupByDepartment(rows: BotRow[]): DeptGroup[] {
  const map = new Map<string, DeptGroup>()
  for (const row of rows) {
    const name = row.department || '未分部门'
    const key = name || '__unassigned__'
    let g = map.get(key)
    if (!g) {
      g = { key, name, bots: [] }
      map.set(key, g)
    }
    g.bots.push(row)
  }
  return [...map.values()].sort((a, b) => {
    if (a.name === '未分部门' && b.name !== '未分部门') return 1
    if (b.name === '未分部门' && a.name !== '未分部门') return -1
    return a.name.localeCompare(b.name, 'zh-CN')
  })
}

export function RightStageBotPickList({
  roles,
  onPick,
}: {
  roles: RightStageEmployeeChatOption[]
  onPick: (role: RightStageEmployeeChatOption) => void
}) {
  const [query, setQuery] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const t = window.setTimeout(() => inputRef.current?.focus(), 0)
    return () => window.clearTimeout(t)
  }, [])

  const rows = useMemo(() => toRows(roles), [roles])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return rows
    return rows.filter(
      (r) =>
        r.title.toLowerCase().includes(q) ||
        r.sub.toLowerCase().includes(q) ||
        r.agent_code.toLowerCase().includes(q) ||
        r.department.toLowerCase().includes(q),
    )
  }, [rows, query])

  const groups = useMemo(() => groupByDepartment(filtered), [filtered])
  const roleByCode = useMemo(() => {
    const m = new Map<string, RightStageEmployeeChatOption>()
    for (const r of roles) {
      const code = String(r.agent_code || '').trim().toLowerCase()
      if (code) m.set(code, r)
    }
    return m
  }, [roles])

  if (!rows.length) {
    return (
      <div className="px-3 py-6 text-center text-ui-sm text-foreground-subtlest">
        暂无可用 BOT，请先在 BOT 页添加
      </div>
    )
  }

  return (
    <div className="flex min-h-0 flex-col gap-2">
      <div className="react-chat-aside-ws-menu-search px-0">
        <input
          ref={inputRef}
          type="search"
          className="react-chat-aside-ws-menu-search-input"
          placeholder="搜索 BOT 或部门…"
          aria-label="搜索 BOT"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation()
              setQuery('')
            }
          }}
        />
      </div>
      <div
        className="react-chat-stage-open-tab-list max-h-[min(60vh,520px)] overflow-y-auto"
        role="listbox"
        aria-label="选择 BOT"
      >
        {groups.map((g) => (
          <div key={g.key} className="mb-1">
            <div className="sticky top-0 z-[1] bg-card/95 px-2.5 py-1.5 text-[11px] font-semibold tracking-wide text-foreground-subtle backdrop-blur-sm">
              {g.name}
              <span className="ml-1.5 font-normal text-foreground-subtlest">{g.bots.length}</span>
            </div>
            {g.bots.map((bot) => {
              const role = roleByCode.get(bot.agent_code.toLowerCase())
              if (!role) return null
              return (
                <button
                  key={bot.agent_code}
                  type="button"
                  role="option"
                  data-side-pane-employee-pick={bot.agent_code}
                  className="react-chat-stage-open-tab-button"
                  title={bot.agent_code}
                  onClick={() => onPick(role)}
                >
                  <span className="react-chat-stage-launcher-avatar shrink-0" aria-hidden>
                    <EmployeeStageAvatar agentCode={bot.agent_code} title={bot.title} size={16} />
                  </span>
                  <span className="min-w-0 flex-1 truncate text-left">
                    <span className="block truncate">{bot.title}</span>
                    {bot.sub ? (
                      <span className="block truncate text-[11px] text-foreground-subtlest">
                        {bot.sub}
                      </span>
                    ) : null}
                  </span>
                </button>
              )
            })}
          </div>
        ))}
        {filtered.length === 0 ? (
          <div className="px-3 py-6 text-center text-ui-sm text-foreground-subtlest">
            {query.trim() ? '无匹配 BOT' : '暂无可用 BOT'}
          </div>
        ) : null}
      </div>
      <div className="px-1 text-[11px] text-foreground-subtlest">
        共 {rows.length} 个在岗 BOT
        {query.trim() ? ` · 匹配 ${filtered.length}` : ''}
      </div>
    </div>
  )
}
