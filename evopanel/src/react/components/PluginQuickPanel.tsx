import { useEffect, useMemo, useState, type CSSProperties, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import '@/styles-bridge.css'
import { resolvePluginIconSource } from '@/lib/pluginIconSource.js'
import { blog } from '../../lib/browser-unified-log.js'
import type { PluginPickerItem } from './PluginPickerModal.js'
import type { SkillPickerItem, SkillSelection } from './SkillPickerModal.js'

/**
 * 聊天「+」快捷面板 — ZCode ChatPromptActionMenu 排版复刻（EvoFlow 品牌）：
 *   「添加」节：附件 / 图片；
 *   「插件」节：小图标 + 名称 + 内联描述的窄行（即点即存）；
 *   「能力」节：技能 / 目标 / 员工 / 语音播报 / 思考与记忆等；
 *   点「技能」展开侧栏飞出层（搜索 + 列表），不再弹出全屏 modal。
 *   底部提示条：@ 添加上下文 · / 选择能力 · $ 选择技能。
 */

export const PLUGIN_QUICK_PANEL_WIDTH = 300
export const PLUGIN_QUICK_SKILL_FLYOUT_WIDTH = 280

export type QuickFlyoutItem = {
  id: string
  label: string
  description?: string
  icon?: string
}

type CapabilityFlyout = 'skill' | 'bot' | 'mcp'

interface RowAction {
  key: string
  label: string
  /** 可省略：省略时不渲染图标占位（用于纯文案行） */
  icon?: ReactNode
  run: () => void
  trailing?: ReactNode
}

/** 额外能力/区段：宿主（如工作台首页）注入自身特有行；主对话不传即完全不变 */
export interface PluginQuickPanelExtraSection {
  title: string
  rows: RowAction[]
}

export function PluginQuickPanel({
  open,
  onClose,
  style,
  plugins,
  loading,
  selected,
  onToggle,
  onPickDocs,
  onPickImages,
  onOpenSkillPicker,
  onOpenGoal,
  onOpenRolePicker,
  onOpenLegacyMenu,
  onInsertText,
  showVoice,
  voiceOn,
  onToggleVoice,
  showRole = false,
  showLegacyMenu = true,
  showHintBar = true,
  onPickEmployee,
  extraAbilityRows,
  extraSections,
  skills,
  skillsLoading = false,
  selectedSkills,
  onToggleSkill,
  onManageSkills,
  bots,
  onPickBot,
  selectedMcps,
  onToggleMcp,
}: {
  open: boolean
  onClose: () => void
  style?: CSSProperties | null
  plugins: PluginPickerItem[]
  loading: boolean
  selected: Array<{ id: string; label: string }>
  onToggle: (item: PluginPickerItem) => void
  onPickDocs: () => void
  onPickImages: () => void
  /** 无 skills 列表时回退；有侧栏飞出时可不传 */
  onOpenSkillPicker?: () => void
  onOpenGoal: () => void
  /** 仅 showRole 时需要；主对话默认不展示预设角色 */
  onOpenRolePicker?: () => void
  onOpenLegacyMenu: () => void
  onInsertText: (text: string) => void
  showVoice: boolean
  voiceOn: boolean
  onToggleVoice: () => void
  /** 「预设角色」行开关（主对话固定主智能体，默认隐藏；其他 Agent 走员工会话） */
  showRole?: boolean
  /** 「思考与记忆…」遗留更多菜单行开关（首页可隐藏） */
  showLegacyMenu?: boolean
  /** 底部 @ / / / $ 提示条开关（首页输入框无这些触发器时隐藏） */
  showHintBar?: boolean
  /** 提供「员工」行的自定义行为（默认向输入框插入 @）；首页传打开智能体选择 */
  onPickEmployee?: () => void
  /** 追加进「能力」节的行（如首页的「记忆」开关） */
  extraAbilityRows?: RowAction[]
  /** 「能力」之后追加的独立区段 */
  extraSections?: PluginQuickPanelExtraSection[]
  /** 传入后点「技能」展开侧栏飞出，不再弹全屏 modal */
  skills?: SkillPickerItem[]
  skillsLoading?: boolean
  selectedSkills?: SkillSelection[]
  onToggleSkill?: (skill: SkillPickerItem) => void
  /** 飞出层「管理技能」；默认跳转设置页技能管理 */
  onManageSkills?: () => void
  /** 传入后「BOT」展开侧栏搜索列表，点选插入 @名字 */
  bots?: QuickFlyoutItem[]
  onPickBot?: (item: QuickFlyoutItem) => void
  /** 已选 MCP id；与 onToggleMcp 一起用，点选即切换 */
  selectedMcps?: Array<{ id: string }>
  onToggleMcp?: (item: QuickFlyoutItem) => void
}) {
  const [flyout, setFlyout] = useState<CapabilityFlyout | null>(null)
  const [flyoutQuery, setFlyoutQuery] = useState('')
  const [mcpItems, setMcpItems] = useState<QuickFlyoutItem[] | null>(null)
  const [mcpLoading, setMcpLoading] = useState(false)

  useEffect(() => {
    if (!open) {
      setFlyout(null)
      setFlyoutQuery('')
    }
  }, [open])

  useEffect(() => {
    if (flyout !== 'mcp' || mcpItems) return
    let cancelled = false
    setMcpLoading(true)
    void import('../../lib/tauri-api.js')
      .then(({ api }) => api.getMCPConfig())
      .then((cfg: { mcp_servers?: Record<string, { enabled?: boolean; description?: string }> }) => {
        if (cancelled) return
        const servers = cfg?.mcp_servers && typeof cfg.mcp_servers === 'object' ? cfg.mcp_servers : {}
        const rows = Object.entries(servers)
          .filter(([, c]) => c?.enabled !== false)
          .map(([name, c]) => ({
            id: name,
            label: name,
            description: String(c?.description || '').trim() || 'MCP 连接器',
          }))
        setMcpItems(rows)
      })
      .catch(() => {
        if (!cancelled) setMcpItems([])
      })
      .finally(() => {
        if (!cancelled) setMcpLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [flyout, mcpItems])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (flyout) {
          setFlyout(null)
          return
        }
        onClose()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose, flyout])

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      const target = e.target instanceof Element ? e.target : null
      if (!target) return
      if (target.closest('[data-plugin-quick-panel], [data-plugin-capability-flyout], .react-chat-icon-attach-btn')) return
      onClose()
    }
    document.addEventListener('click', onDown)
    return () => document.removeEventListener('click', onDown)
  }, [open, onClose])

  const selectedIds = useMemo(() => new Set(selected.map((p) => p.id)), [selected])
  const selectedSkillNames = useMemo(
    () => new Set((selectedSkills || []).map((s) => s.name)),
    [selectedSkills],
  )

  const selectedMcpIds = useMemo(
    () => new Set((selectedMcps || []).map((m) => m.id)),
    [selectedMcps],
  )

  const filteredSkills = useMemo(() => {
    const list = skills || []
    const q = flyoutQuery.trim().toLowerCase()
    if (!q || flyout !== 'skill') return list
    return list.filter((s) => {
      return (
        String(s.name || '').toLowerCase().includes(q) ||
        String(s.label || '').toLowerCase().includes(q) ||
        String(s.description || '').toLowerCase().includes(q)
      )
    })
  }, [skills, flyoutQuery, flyout])

  const filteredBots = useMemo(() => {
    const list = bots || []
    const q = flyoutQuery.trim().toLowerCase()
    if (!q || flyout !== 'bot') return list
    return list.filter((b) => {
      return (
        b.id.toLowerCase().includes(q) ||
        b.label.toLowerCase().includes(q) ||
        String(b.description || '').toLowerCase().includes(q)
      )
    })
  }, [bots, flyoutQuery, flyout])

  const filteredMcps = useMemo(() => {
    const list = mcpItems || []
    const q = flyoutQuery.trim().toLowerCase()
    if (!q || flyout !== 'mcp') return list
    return list.filter((m) => {
      return (
        m.id.toLowerCase().includes(q) ||
        m.label.toLowerCase().includes(q) ||
        String(m.description || '').toLowerCase().includes(q)
      )
    })
  }, [mcpItems, flyoutQuery, flyout])

  const openFlyout = (key: CapabilityFlyout) => {
    setFlyout((cur) => (cur === key ? null : key))
    setFlyoutQuery('')
  }

  const openSkillUi = () => {
    if (skills && onToggleSkill) {
      openFlyout('skill')
      return
    }
    onClose()
    onOpenSkillPicker?.()
  }

  if (!open || typeof document === 'undefined') return null

  const addRows: RowAction[] = [
    {
      key: 'docs',
      label: '附件',
      icon: (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" />
        </svg>
      ),
      run: () => { onClose(); onPickDocs() },
    },
    {
      key: 'images',
      label: '图片',
      icon: (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <rect x="3" y="3" width="18" height="18" rx="2" />
          <circle cx="8.5" cy="8.5" r="1.5" />
          <path d="M21 15l-5-5L5 21" />
        </svg>
      ),
      run: () => { onClose(); onPickImages() },
    },
  ]

  const abilityRows: RowAction[] = [
    {
      key: 'skill',
      label: '技能',
      icon: (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 2l1.2 4.5L18 8l-4.8 1.5L12 14l-1.2-4.5L6 8l4.8-1.5L12 2z" />
          <path d="M19 14l.8 2.8L23 18l-3.2 1.2L19 22l-.8-2.8L15 18l3.2-1.2L19 14z" />
        </svg>
      ),
      run: openSkillUi,
      trailing:
        skills && onToggleSkill ? (
          <span className="ml-auto flex items-center gap-1.5 text-foreground-subtle" aria-hidden>
            {selectedSkillNames.size > 0 ? (
              <span className="rounded-full bg-foreground/10 px-1.5 py-0.5 text-[10px] leading-4 text-foreground">
                {selectedSkillNames.size}
              </span>
            ) : null}
            <span className="text-ui-sm">›</span>
          </span>
        ) : undefined,
    },
    {
      key: 'goal',
      label: '目标',
      icon: (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
          <path d="M12 5v14M5 12h14" />
        </svg>
      ),
      run: () => { onClose(); onOpenGoal() },
    },
    {
      key: 'bot',
      label: 'BOT',
      icon: (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" />
          <circle cx="9" cy="7" r="4" />
        </svg>
      ),
      run: () => {
        if (bots && onPickBot) {
          openFlyout('bot')
          return
        }
        onClose()
        if (onPickEmployee) onPickEmployee()
        else onInsertText('@')
      },
      trailing:
        bots && onPickBot ? (
          <span className="ml-auto text-ui-sm text-foreground-subtle" aria-hidden>›</span>
        ) : undefined,
    },
    {
      key: 'mcp',
      label: 'MCP',
      icon: (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
          <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
        </svg>
      ),
      run: () => openFlyout('mcp'),
      trailing: (
        <span className="ml-auto flex items-center gap-1.5 text-foreground-subtle" aria-hidden>
          {selectedMcpIds.size > 0 ? (
            <span className="rounded-full bg-foreground/10 px-1.5 py-0.5 text-[10px] leading-4 text-foreground">
              {selectedMcpIds.size}
            </span>
          ) : null}
          <span className="text-ui-sm">›</span>
        </span>
      ),
    },
    ...(showRole
      ? [
          {
            key: 'role',
            label: '预设角色',
            icon: (
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <circle cx="12" cy="8" r="4" />
                <path d="M4 21v-1a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v1" />
              </svg>
            ),
            run: () => { onClose(); onOpenRolePicker?.() },
          } as RowAction,
        ]
      : []),
    ...(showVoice
      ? [
          {
            key: 'voice',
            label: voiceOn ? '语音播报 · 已开启' : '语音播报',
            icon: (
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M11 5L6 9H2v6h4l5 4V5z" />
                <path d="M15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13" />
              </svg>
            ),
            run: () => { onToggleVoice() },
            trailing: voiceOn ? (
              <span className="rounded-full bg-foreground/10 px-1.5 py-0.5 text-[10px] leading-4 text-foreground">开</span>
            ) : undefined,
          } as RowAction,
        ]
      : []),
    ...(showLegacyMenu
      ? [
          {
            key: 'legacy',
            label: '思考与记忆…',
            icon: (
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
                <circle cx="5" cy="12" r="1" />
                <circle cx="12" cy="12" r="1" />
                <circle cx="19" cy="12" r="1" />
              </svg>
            ),
            run: () => { onClose(); onOpenLegacyMenu() },
          } as RowAction,
        ]
      : []),
    ...(extraAbilityRows || []),
  ]

  const renderSection = (title: string, rows: Array<{ key: string; node: ReactNode }>) => (
    <div className="px-1.5 pb-1">
      <div className="px-2 pb-1 pt-2.5 text-ui-xs font-semibold tracking-wide text-foreground-subtle">
        {title}
      </div>
      {rows.map((row) => (
        <div key={row.key}>{row.node}</div>
      ))}
    </div>
  )

  const renderAbilityRow = (row: RowAction) => (
    <button
      type="button"
      className={`flex w-full items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-left transition-colors duration-100 hover:bg-hover ${
        flyout && row.key === flyout ? 'bg-selected' : ''
      }`}
      onClick={row.run}
    >
      {row.icon ? (
        <span className="flex-none text-foreground-subtle" aria-hidden>
          {row.icon}
        </span>
      ) : null}
      <span className="text-ui-sm font-medium text-foreground">{row.label}</span>
      {row.trailing}
    </button>
  )

  const panelLeft =
    style && typeof style.left === 'number'
      ? style.left
      : typeof style?.left === 'string'
        ? Number.parseFloat(style.left)
        : 16
  const flyoutLeft = Number.isFinite(panelLeft)
    ? Math.min(
        panelLeft + PLUGIN_QUICK_PANEL_WIDTH + 8,
        typeof window !== 'undefined'
          ? window.innerWidth - PLUGIN_QUICK_SKILL_FLYOUT_WIDTH - 10
          : panelLeft + PLUGIN_QUICK_PANEL_WIDTH + 8,
      )
    : panelLeft

  const flyoutMeta: Record<CapabilityFlyout, { placeholder: string; empty: string; manageLabel: string; manageHash: string }> = {
    skill: { placeholder: '搜索技能', empty: '暂无技能', manageLabel: '管理技能', manageHash: '/settings?tab=skill-management' },
    bot: { placeholder: '搜索 BOT', empty: '暂无 BOT', manageLabel: '管理 BOT', manageHash: '/proactive' },
    mcp: { placeholder: '搜索 MCP', empty: '暂无 MCP', manageLabel: '管理 MCP', manageHash: '/settings?tab=mcp-connectors' },
  }

  const flyoutRows: Array<{ id: string; label: string; description: string; icon?: string; active: boolean; onPick: () => void }> =
    flyout === 'skill'
      ? filteredSkills.map((s) => ({
          id: s.name,
          label: s.label || s.name,
          description: String(s.description || '').replace(/\s+/g, ' ').trim(),
          icon: s.icon || '🧩',
          active: selectedSkillNames.has(s.name),
          onPick: () => onToggleSkill?.(s),
        }))
      : flyout === 'bot'
        ? filteredBots.map((b) => ({
            id: b.id,
            label: b.label || b.id,
            description: String(b.description || '').replace(/\s+/g, ' ').trim(),
            icon: b.icon || '🤖',
            active: false,
            onPick: () => {
              onPickBot?.(b)
              onClose()
            },
          }))
        : flyout === 'mcp'
          ? filteredMcps.map((m) => ({
              id: m.id,
              label: m.label || m.id,
              description: String(m.description || '').replace(/\s+/g, ' ').trim(),
              icon: m.icon || '🔗',
              active: selectedMcpIds.has(m.id),
              onPick: () => onToggleMcp?.(m),
            }))
          : []

  const flyoutLoading = flyout === 'skill' ? skillsLoading : flyout === 'mcp' ? mcpLoading : false
  const meta = flyout ? flyoutMeta[flyout] : null

  const capabilityFlyout =
    flyout && meta
      ? createPortal(
          <div
            data-plugin-capability-flyout
            className="zcode-bridge-root flex flex-col overflow-hidden rounded-2xl border border-border bg-background text-foreground shadow-2xl"
            style={{
              position: 'fixed',
              left: flyoutLeft,
              bottom: style?.bottom,
              top: style?.top,
              width: PLUGIN_QUICK_SKILL_FLYOUT_WIDTH,
              maxWidth: '90vw',
              maxHeight: style?.maxHeight ?? '56vh',
              zIndex: (typeof style?.zIndex === 'number' ? style.zIndex : 10060) + 1,
            }}
          >
            <div className="px-2.5 pt-2.5 pb-1.5">
              <label className="flex items-center gap-2 rounded-xl bg-[color-mix(in_srgb,var(--foreground,#0f172a)_6%,transparent)] px-3 py-2">
                <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true" className="flex-none text-foreground-subtle opacity-70">
                  <circle cx="11" cy="11" r="7" />
                  <path d="M20 20l-3.2-3.2" />
                </svg>
                <input
                  type="search"
                  value={flyoutQuery}
                  onChange={(e) => setFlyoutQuery(e.target.value)}
                  placeholder={meta.placeholder}
                  aria-label={meta.placeholder}
                  className="min-w-0 flex-1 appearance-none border-0 bg-transparent p-0 text-[13px] leading-5 text-foreground outline-none ring-0 placeholder:text-foreground-subtle focus:border-0 focus:outline-none focus:ring-0"
                  autoFocus
                />
              </label>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-1.5 pb-1.5">
              {flyoutLoading ? (
                <div className="px-2.5 py-3 text-ui-sm text-foreground-subtle">加载中…</div>
              ) : flyoutRows.length === 0 ? (
                <div className="px-2.5 py-3 text-ui-sm text-foreground-subtle">{meta.empty}</div>
              ) : (
                flyoutRows.map((row) => (
                  <button
                    key={row.id}
                    type="button"
                    className={`flex w-full items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-left transition-colors duration-100 ${
                      row.active ? 'bg-selected' : 'hover:bg-hover'
                    }`}
                    onClick={row.onPick}
                    title={row.description || row.label}
                  >
                    <span className="flex h-5 w-5 flex-none items-center justify-center text-[14px]" aria-hidden>
                      {row.icon || '•'}
                    </span>
                    <span className="min-w-0 flex-1 overflow-hidden">
                      <span className="block truncate text-ui-sm font-medium leading-5 text-foreground">
                        {row.label}
                      </span>
                      {row.description ? (
                        <span className="block truncate text-[11px] leading-4 text-foreground-subtle">
                          {row.description}
                        </span>
                      ) : null}
                    </span>
                    {row.active ? (
                      <span className="flex-none text-ui-xs text-foreground-subtle">已选</span>
                    ) : null}
                  </button>
                ))
              )}
            </div>
            <div className="border-t border-border/70 px-1.5 py-1.5">
              <button
                type="button"
                className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-left text-ui-sm text-foreground transition-colors hover:bg-hover"
                onClick={() => {
                  onClose()
                  if (flyout === 'skill' && onManageSkills) {
                    onManageSkills()
                    return
                  }
                  try {
                    window.location.hash = meta.manageHash
                  } catch {
                    /* ignore */
                  }
                }}
              >
                <span className="flex-none text-foreground-subtle" aria-hidden>
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z" />
                    <path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9c.3.6.9 1 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" />
                  </svg>
                </span>
                {meta.manageLabel}
              </button>
            </div>
          </div>,
          document.body,
        )
      : null

  return (
    <>
      {createPortal(
        <div
          data-plugin-quick-panel
          className="zcode-bridge-root flex flex-col overflow-hidden rounded-2xl border border-border bg-background text-foreground shadow-2xl"
          style={{ ...(style || {}), width: PLUGIN_QUICK_PANEL_WIDTH, maxWidth: '94vw' }}
        >
          <div className="max-h-[56vh] overflow-y-auto px-1.5 py-1.5">
            {/* ── 添加 ── */}
            {renderSection(
              '添加',
              addRows.map((row) => ({
                key: row.key,
                node: (
                  <button
                    type="button"
                    className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-left transition-colors duration-100 hover:bg-hover"
                    onClick={row.run}
                  >
                    <span className="flex-none text-foreground-subtle" aria-hidden>
                      {row.icon}
                    </span>
                    <span className="text-ui-sm font-medium text-foreground">{row.label}</span>
                  </button>
                ),
              })),
            )}

            {/* ── 插件 ── */}
            {renderSection(
              '插件',
              loading
                ? [{ key: 'loading', node: <div className="px-2.5 py-2 text-ui-sm text-foreground-subtle">加载中…</div> }]
                : plugins.length === 0
                  ? [{
                      key: 'empty',
                      node: (
                        <div className="px-2.5 py-2 text-ui-sm text-foreground-subtle">
                          暂无已启用插件 — 设置 → 插件市场安装
                        </div>
                      ),
                    }]
                  : plugins.map((p) => {
                      const active = selectedIds.has(p.id)
                      return {
                        key: p.id,
                        node: (
                          <button
                            type="button"
                            className={`flex w-full items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-left transition-colors duration-100 ${
                              active ? 'bg-selected' : 'hover:bg-hover'
                            }`}
                            onClick={() => {
                              blog(
                                'info',
                                `[plugin-panel] toggle id=${p.id} turning ${selectedIds.has(p.id) ? 'off' : 'on'}`,
                              )
                              onToggle(p)
                              if (!selectedIds.has(p.id)) onClose()
                            }}
                            title={p.description}
                          >
                            <span
                              className="flex h-5 w-5 flex-none items-center justify-center overflow-hidden"
                              aria-hidden
                            >
                              {(() => {
                                const resolved = resolvePluginIconSource(p.id, p.iconUrl)
                                return resolved ? (
                                  <img src={resolved} alt="" className="h-[18px] w-[18px] object-contain" />
                                ) : (
                                  <span className="flex h-[18px] w-[18px] items-center justify-center rounded bg-hover text-[10px]">
                                    🧩
                                  </span>
                                )
                              })()}
                            </span>
                            <span className="min-w-0 flex-1">
                              <span className="block truncate text-ui-sm font-medium text-foreground">
                                {p.label || p.name}
                              </span>
                              {p.description ? (
                                <span className="mt-0.5 block truncate text-[11px] leading-4 text-foreground-subtle">
                                  {p.description.replace(/\s+/g, ' ').trim()}
                                </span>
                              ) : null}
                            </span>
                            {active ? (
                              <span className="flex-none text-ui-xs text-foreground-subtle">已选</span>
                            ) : null}
                          </button>
                        ),
                      }
                    }),
            )}

            {/* ── 能力 ── */}
            {renderSection(
              '能力',
              abilityRows.map((row) => ({
                key: row.key,
                node: renderAbilityRow(row),
              })),
            )}

            {/* ── 宿主注入区段 ── */}
            {(extraSections || []).map((section) =>
              renderSection(
                section.title,
                section.rows.map((row) => ({ key: row.key, node: renderAbilityRow(row) })),
              ),
            )}
          </div>

          {/* ── 底部提示条 ── */}
          {showHintBar ? (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border/70 px-3 py-2 text-ui-sm text-foreground-subtle">
            <button
              type="button"
              className="flex items-center gap-1.5 transition-colors hover:text-foreground"
              onClick={() => { onInsertText('@'); onClose() }}
            >
              <span className="flex h-[18px] w-[18px] items-center justify-center rounded border border-border text-[10px]">@</span>
              添加上下文
            </button>
            <button
              type="button"
              className="flex items-center gap-1.5 transition-colors hover:text-foreground"
              onClick={() => { onInsertText('/'); onClose() }}
            >
              <span className="flex h-[18px] w-[18px] items-center justify-center rounded border border-border text-[10px]">/</span>
              选择能力
            </button>
            <button
              type="button"
              className="flex items-center gap-1.5 transition-colors hover:text-foreground"
              onClick={openSkillUi}
            >
              <span className="flex h-[18px] w-[18px] items-center justify-center rounded border border-border text-[10px]">$</span>
              选择技能
            </button>
          </div>
          ) : null}
        </div>,
        document.body,
      )}
      {capabilityFlyout}
    </>
  )
}
