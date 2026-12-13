import {
  closestCenter,
  DndContext,
  DragOverlay,
  PointerSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
  type DragStartEvent,
} from '@dnd-kit/core'
import { horizontalListSortingStrategy, SortableContext, useSortable } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import {
  BotIcon,
  ChevronsDownIcon,
  ChevronLeftIcon,
  FolderIcon,
  GlobeIcon,
  NetworkIcon,
  PanelRightCloseIcon,
  PanelRightIcon,
  PlusIcon,
  PuzzleIcon,
  SquareTerminalIcon,
  UsersIcon,
  WorkflowIcon,
  XIcon,
  type LucideIcon,
} from 'lucide-react'
import { cn } from '@zcode/ui/components/lib/utils.js'
import { Button } from '@zcode/ui/components/ui/button.js'
import { createPortal } from 'react-dom'
import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react'
import {
  replayThemeIntoBridgeRoots,
  useHostResolvedTheme,
} from '@zcode/ui/useTheme.js'
import '@/styles-bridge.css'
import { RightStageTabActiveProvider } from '../v4/right-stage-tab-active.js'
import {
  defaultTitleForKind,
  describeOpenedBy,
  normalizeRightStageKind,
  parseOpenedBy,
  type RightStageSurface,
} from '../../lib/right-stage/right-stage-types.js'
import type { RecentClosedRightStageTab } from '../../lib/right-stage/right-stage-store.js'
import { getRightStageKind, UnknownStageKind } from '../../lib/right-stage/right-stage-registry.js'
import { Popover, PopoverContent, PopoverTrigger } from './ui/popover.js'
import { KindTabIcon } from './RightStageTabIcon.js'
import { XiaomiStageAvatar } from './XiaomiStageAvatar.js'
import { EmployeeStageAvatar } from './EmployeeStageAvatar.js'
import {
  RightStageWorkflowPickList,
  type RightStageWorkflowPickOption,
} from './RightStageWorkflowPickList.js'
import { RightStageAgentAppPickList } from './RightStageAgentAppPickList.js'
import { RightStageTabOverview } from './RightStageTabOverview.js'
import { agentCodeFromShellPagePath } from '../../lib/right-stage/open-shell-page-stage.js'
import {
  resolveStageTabsOverflow,
  resolveStageTabsOverflowEdges,
} from './rightStageTabLayout.js'
import { useGlobalOverlayWhen } from '../hooks/useGlobalOverlayWhen.js'
import { TAURI_HEADER_CELL_DRAG_PROPS } from '../chat-app/utils/desktop-workspace.js'

/**
 * 失活仍挂载：切签像浏览器标签一样保活。
 *
 * 入列标准是「**重建成本高或会丢状态**」，不是「是右栏面板」：
 * - browser / web-embed：原生 WebView2 宿主与页面现场，卸载即丢；
 * - terminal / write：流式内容只在挂载期接收，卸载会漏 chunk；
 * - file / codeViewer / subagentTranscript / workspace-browse：滚动位置、树展开态、已加载内容；
 * - collab-workflow / mind-map / summary：异步数据与画布状态，重建会闪一下。
 *
 * 刻意不包含的 kind：
 * - `news-dashboard`：挂载即 fetch 并起 30 分钟定时器，失活常驻会持续联网，而它的数据
 *   本来就是低频刷新，切回来重新拉一次即可；
 * - `platform-feedback`：纯展示（无副作用、无异步），重建零成本。
 *   两者都靠 RightStageTabIcon + title 维持标签条外观，切回时按需挂载。
 */
const FORCE_MOUNT_KINDS = new Set([
  'browser',
  'file',
  'terminal',
  // 交互式 PTY：切签保活，避免卸载 dispose shell
  'interactive-terminal',
  // summary：chat 渲染面里恒返回 null（死载荷），失活不值得常驻——2026-11-05 收敛移除
  'write',
  'workspace-browse',
  'collab-workflow',
  'mind-map',
  'web-embed',
  'codeViewer',
  'subagentTranscript',
  'collabSubtaskTranscript',
  'employeeProcess',
  'xiaomi',
])

export type RightStageLauncherItemId =
  | 'xiaomi'
  | 'employee-chat'
  | 'browser'
  | 'workspace'
  | 'terminal'
  | 'workflow'
  | 'mind-map'
  | 'summary'
  /** Agent 应用（已安装的 UI 应用）：选一个在右侧开 web-embed 标签。 */
  | 'agent-app'

export type RightStageLauncherItem = {
  id: RightStageLauncherItemId
  label: string
  description?: string
  icon: LucideIcon
  /** 有则优先于 Lucide icon（如小V 用角色头像）。 */
  iconNode?: ReactNode
  onOpen: () => void
}

/** 「员工对话」选择器里的一行。 */
export type RightStageEmployeeChatOption = {
  agent_code: string
  role_name?: string
  agent_name?: string
  department?: string
}

type StageTabContextMenu = {
  key: string
  x: number
  y: number
}

function tabKeyOf(tab: RightStageSurface): string {
  return `${normalizeRightStageKind(tab.kind)}:${tab.id}`
}

function tabTitleOf(tab: RightStageSurface): string {
  const kind = normalizeRightStageKind(tab.kind)
  if (kind === 'employeeProcess') {
    const roleName = String(tab.data?.roleName || tab.data?.title || '').trim()
    const code = String(tab.data?.agentCode || tab.data?.agent_code || '').trim()
    const titled = String(tab.title || '').trim()
    // 优先岗位中文名；避免页签只剩 agent_code
    for (const cand of [roleName, titled]) {
      if (!cand) continue
      if (code && cand.toLowerCase() === code.toLowerCase()) continue
      if (cand === '执行过程' || cand === '查看进度' || cand === '进度') continue
      return cand
    }
    return roleName || titled || code || defaultTitleForKind(tab.kind)
  }
  return tab.title?.trim() || defaultTitleForKind(tab.kind)
}

/**
 * StageTabChip — ZCode SidePaneTabTrigger 同款视觉配方（换装 2026-10-25）：
 * class 对齐 vendored SidePaneTabTrigger chip（等宽收缩 / text-ui-base / bg-hover /
 * data-active:bg-selected / mask 渐隐 / hover 关闭钮 / 中键关闭）。
 * 默认宽于上游 9.75rem：多签 ~12rem、单签 ~16rem（中文标题可读），仍不 grow 满栏。
 * 未直接复用该组件：它强绑 WorkspaceSidePaneTab 判别联合；数据管道保持 EvoFlow 自有。
 * 根节点用 div：关闭钮是 button，避免嵌套 button 被生产包改 DOM。
 */
function StageTabChip({
  tab,
  active,
  alone = false,
  agentLabelMap,
  onActivate,
  onClose,
  onContextMenu,
}: {
  tab: RightStageSurface
  active: boolean
  /** 仅一枚标签时放宽 max-width，标题可读；多签仍等宽弹性、不抢拖窗区。 */
  alone?: boolean
  /**
   * 【self-evolution-bot · 2026-11-23 · 第128轮 · 模型:deepseek-v4.1-flash】
   * agent_code → 岗位中文名。有中文名就不显示裸 code（`agent:e8f1…` 对用户无意义）。
   */
  agentLabelMap?: Record<string, string> | null
  onActivate: (key: string) => void
  onClose: (key: string) => void
  onContextMenu: (key: string, x: number, y: number) => void
}) {
  const key = tabKeyOf(tab)
  const title = tabTitleOf(tab)
  const kind = normalizeRightStageKind(tab.kind)
  const faviconUrl = kind === 'browser' ? String(tab.data?.faviconUrl || '') : ''
  const empCode =
    kind === 'employeeProcess'
      ? String(tab.data?.agentCode || tab.data?.agent_code || '').trim()
      : kind === 'shell-page'
        ? String(tab.data?.agentCode || tab.data?.agent_code || '').trim() ||
          agentCodeFromShellPagePath(
            String(tab.data?.path || tab.data?.route || ''),
          )
        : ''
  const empTitle =
    kind === 'employeeProcess' || (kind === 'shell-page' && empCode)
      ? String(
          tab.data?.roleName ||
            tab.data?.entityLabel ||
            tab.data?.title ||
            title ||
            '',
        ).trim()
      : ''
  const wasDraggingRef = useRef(false)
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: key,
  })
  // 横向 tabs 固定高度：钳回 dnd-kit 携带的 scale，避免拖拽时被临时压缩/拉伸（ZCode 同款）。
  const normalizedTransform = transform
    ? { ...transform, scaleX: 1, scaleY: 1 }
    : null
  const style: CSSProperties = {
    transform: CSS.Transform.toString(normalizedTransform),
    transition,
    zIndex: isDragging ? 10 : undefined,
    opacity: isDragging ? 0.85 : 1,
  }
  if (isDragging) wasDraggingRef.current = true

  // 【self-evolution-bot · 2026-11-23 · 第128轮 · 模型:deepseek-v4.1-flash】
  // 改了什么：签上显示「谁打开的」——tooltip 写全量文案，签面加一枚极小的角标字，
  //   并把三态写进 data-opened-by / data-opened-by-kind 供 UI 实测与排障读取。
  // 为什么（用户 2026-11-23 原话）：「我在 A 这个地方打开了一个截图，但是我在其他地方
  //   看到这个截图，却不知道是谁打开的，就容易错乱。」没有溯源就只能靠猜会话键。
  // 判据：`openedBy` 为空时**不显示任何角标**（不猜、不占位）；三态各用自己的字符，
  //   用户=「我」、智能体=「AI」、会话=「会话」，颜色也不同，肉眼一眼能分。
  const openedByText = describeOpenedBy(tab.openedBy, agentLabelMap)
  const openedByInfo = parseOpenedBy(tab.openedBy)

  return (
    <div
      ref={setNodeRef}
      data-tauri-no-drag
      data-side-pane-tab-id={key}
      data-alone={alone ? '1' : undefined}
      data-active={active ? '' : undefined}
      data-state={active ? 'active' : 'inactive'}
      data-opened-by={tab.openedBy || undefined}
      data-opened-by-kind={openedByInfo?.kind}
      title={openedByText ? `${title} — ${openedByText}打开的` : title}
      style={style}
      {...attributes}
      {...listeners}
      // dnd-kit 的 attributes 带 role="button"/tabIndex，必须放在展开后覆盖为 tab 语义。
      role="tab"
      aria-selected={active}
      tabIndex={0}
      onPointerDown={(event) => {
        listeners?.onPointerDown?.(event)
        event.preventDefault()
      }}
      onClick={(event) => {
        // 中键先在 click 阶段拦截，避免关闭前把 inactive tab 激活（ZCode 同款）。
        if (event.button === 1) {
          event.preventDefault()
          event.stopPropagation()
          return
        }
        if (wasDraggingRef.current) {
          wasDraggingRef.current = false
          event.preventDefault()
          return
        }
        onActivate(key)
      }}
      onAuxClick={(event) => {
        // 中键 = 关闭该签，active tab 保持不变（ZCode 同款）。
        if (event.button !== 1) return
        event.preventDefault()
        event.stopPropagation()
        onClose(key)
      }}
      onKeyDown={(event) => {
        if (event.key !== 'Enter' && event.key !== ' ') return
        event.preventDefault()
        onActivate(key)
      }}
      onContextMenu={(e) => {
        e.preventDefault()
        e.stopPropagation()
        onContextMenu(key, e.clientX, e.clientY)
      }}
      className={cn(
        // 宽度走 react-chat.css [data-side-pane-tab-id]；这里只管外观。
        // 单签禁止 shrink 到 60px（否则标题只剩 1～2 个字）。
        'react-chat-stage-tab-chip group relative inline-flex items-center gap-1',
        '!h-7 justify-start overflow-hidden rounded-md border px-1.5 pr-2 text-ui-base font-medium whitespace-nowrap transition-all focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-1 focus-visible:outline-ring',
        '!border-transparent !bg-transparent text-foreground-subtle !rounded-lg',
        'hover:text-foreground',
        !active && 'hover:!bg-hover',
        'data-active:!bg-selected data-active:text-foreground',
        'cursor-default outline-none',
        isDragging && 'cursor-grabbing shadow-md',
      )}
    >
      <span
        data-side-pane-tab-content=""
        className={cn(
          'flex min-w-0 flex-1 items-center gap-1 overflow-hidden whitespace-nowrap [mask-image:linear-gradient(to_right,black_calc(100%-var(--tab-fade-offset)-0.5rem),transparent_calc(100%-var(--tab-fade-offset)))]',
          active ? '[--tab-fade-offset:1.25rem]' : '[--tab-fade-offset:0px]',
          'group-hover:[--tab-fade-offset:1.25rem] group-focus-within:[--tab-fade-offset:1.25rem]',
        )}
      >
        <span className="flex size-4 shrink-0 items-center justify-center">
          <KindTabIcon
            kind={kind}
            faviconUrl={faviconUrl}
            agentCode={empCode || undefined}
            agentTitle={empTitle || undefined}
          />
        </span>
        {/* 【self-evolution-bot · 2026-11-23 · 第128轮续 · 模型:deepseek-v4.1-flash】
            改了什么：签面上**不再常显**任何归属角标，归属只在鼠标移上去时通过签的
            `title` 悬停提示看到；签上平时只有 icon + 标题，横向空间零占用。
            为什么（用户 2026-11-23 原话）：「这个鼠标移动上去再显示就行了，不需要很明显地
              显示，不然的话很占空间」「右侧本来卡片的位置，标题占用的空间就很小了」
              「让 AI 能看懂就可以了……这个后面主要是让 AI 看，或者鼠标移上去看」。
            为什么不做悬停浮层：签根节点与内容容器都带 `overflow-hidden` + 右端
              `mask-image` 渐隐，浮层会被裁掉或淡到看不清，等于白做。
            判据：归属的可读面只有两处——① 悬停（`title`，见本组件根节点的
              `${title} — ${openedByText}打开的`）；② 机读（根节点 `data-opened-by` /
              `data-opened-by-kind` + 上报 payload 的 `tabs[].openedBy`，AI 走
              `platform action=ui.current` 即可读到）。**没有任何常显像素**。 */}
        <span data-side-pane-tab-title="" className="min-w-0 truncate whitespace-nowrap">
          {title}
        </span>
      </span>
      <button
        type="button"
        aria-label={`关闭 ${title}`}
        className={cn(
          'absolute right-1 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded-md text-foreground-subtle hover:bg-hover hover:text-foreground',
          !active &&
            'pointer-events-none opacity-0 group-hover:pointer-events-auto group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:opacity-100',
        )}
        onPointerDown={(event) => {
          event.stopPropagation()
        }}
        onClick={(event) => {
          event.preventDefault()
          event.stopPropagation()
          onClose(key)
        }}
        onContextMenu={(e) => {
          e.preventDefault()
          e.stopPropagation()
          onContextMenu(key, e.clientX, e.clientY)
        }}
      >
        <XIcon className="size-3" />
      </button>
    </div>
  )
}

export type RightStagePanelProps = {
  tabs: RightStageSurface[]
  activeKey: string | null
  recentClosed: RecentClosedRightStageTab[]
  onActivateTab: (key: string) => void
  onCloseTab: (key: string) => void
  onCloseOtherTabs?: (keepKey: string) => void
  onCloseAllTabs?: () => void
  onReorderTab: (activeId: string, overId: string) => void
  onReopenClosedTab: (key: string) => void
  /** 折叠侧栏（保留 tabs 缓存），不是 hideAll。 */
  onCollapse: () => void
  launcherItems: RightStageLauncherItem[]
  /** 「员工对话」可选员工列表；缺省或空则点该项时 toast/提示由 onPick 侧处理。 */
  employeeChatRoles?: RightStageEmployeeChatOption[]
  /** 选中员工后打开 employeeProcess 标签。 */
  onPickEmployeeChat?: (role: RightStageEmployeeChatOption) => void
  /** 当前会话已绑定的协作主任务（选择器置顶「当前会话」）。 */
  sessionWorkflowTaskId?: string
  /** 选中工作流后打开 collab-workflow 标签。 */
  onPickWorkflow?: (opt: RightStageWorkflowPickOption) => void
  /**
   * 选中 Agent 应用（已安装的 UI 应用 id）后，在右侧打开该应用。
   * 缺省时「Agent 应用」入口不出现。
   */
  onPickAgentApp?: (appId: string) => void
  renderContent?: (surface: RightStageSurface) => ReactNode
}

export type { RightStageWorkflowPickOption }

export const RightStagePanel = memo(function RightStagePanel({
  tabs,
  activeKey,
  recentClosed,
  onActivateTab,
  onCloseTab,
  onCloseOtherTabs,
  onCloseAllTabs,
  onReorderTab,
  onReopenClosedTab,
  onCollapse,
  launcherItems,
  employeeChatRoles = [],
  onPickEmployeeChat,
  sessionWorkflowTaskId = '',
  onPickWorkflow,
  onPickAgentApp,
  renderContent,
}: RightStagePanelProps) {
  const [draggingKey, setDraggingKey] = useState<string | null>(null)
  const [overviewOpen, setOverviewOpen] = useState(false)
  const [addMenuOpen, setAddMenuOpen] = useState(false)
  const [pickEmployeeOpen, setPickEmployeeOpen] = useState(false)
  const [pickWorkflowOpen, setPickWorkflowOpen] = useState(false)
  const [pickAgentAppOpen, setPickAgentAppOpen] = useState(false)
  const [tabCtx, setTabCtx] = useState<StageTabContextMenu | null>(null)
  const viewportRef = useRef<HTMLDivElement | null>(null)
  const [viewportWidth, setViewportWidth] = useState(0)
  // 【2026-11-21 · 第104轮】签的收缩下限实测值：CSS 写的是 7.5rem，实际像素随宿主根字号变
  //（本例 13.6px → 102px）。溢出预算必须用实测值，否则比真实布局早 18px/签进入滚动。
  const [tabMinWidthPx, setTabMinWidthPx] = useState(0)
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 4 } }))

  // 标签条用 text-foreground-subtle 等 zcode token；不在 .zcode-bridge-root.dark 下
  // 会落到 @theme 浅色值（深灰字）→ 暗色宿主上「小V」几乎看不见。
  const hostTheme = useHostResolvedTheme()
  useLayoutEffect(() => {
    replayThemeIntoBridgeRoots(hostTheme === 'dark' ? 'zai-dark' : 'zai-light')
  }, [hostTheme])

  useEffect(() => {
    if (!tabCtx) return
    const close = () => setTabCtx(null)
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close()
    }
    window.addEventListener('mousedown', close)
    window.addEventListener('keydown', onKey)
    window.addEventListener('blur', close)
    return () => {
      window.removeEventListener('mousedown', close)
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('blur', close)
    }
  }, [tabCtx])

  // 功能页「+」跳主对话后兑现：打开 BOT / 工作流 / Agent 应用选择器
  useEffect(() => {
    const onPendingPick = (ev: Event) => {
      const id = String((ev as CustomEvent<{ id?: string }>).detail?.id || '').trim()
      if (id === 'employee-chat') {
        setAddMenuOpen(false)
        setPickWorkflowOpen(false)
        setPickAgentAppOpen(false)
        setPickEmployeeOpen(true)
        return
      }
      if (id === 'workflow' && onPickWorkflow) {
        setAddMenuOpen(false)
        setPickEmployeeOpen(false)
        setPickAgentAppOpen(false)
        setPickWorkflowOpen(true)
        return
      }
      if (id === 'agent-app' && onPickAgentApp) {
        setAddMenuOpen(false)
        setPickEmployeeOpen(false)
        setPickWorkflowOpen(false)
        setPickAgentAppOpen(true)
      }
    }
    window.addEventListener('evopanel:right-stage-pending-pick', onPendingPick as EventListener)
    return () =>
      window.removeEventListener('evopanel:right-stage-pending-pick', onPendingPick as EventListener)
  }, [onPickWorkflow, onPickAgentApp])

  const openTabContextMenu = useCallback((key: string, x: number, y: number) => {
    setTabCtx({ key, x, y })
  }, [])

  /** 菜单/拖拽进行中强制露出标签条，避免 Portal 弹出后 mouseleave 把条收回去。 */
  const chromeForcedOpen =
    overviewOpen ||
    addMenuOpen ||
    pickEmployeeOpen ||
    pickWorkflowOpen ||
    pickAgentAppOpen ||
    !!tabCtx ||
    !!draggingKey
  // 原生 WebView2 不吃 CSS z-index；下拉/总览打开时先藏 HWND，否则菜单被网页挡住。
  useGlobalOverlayWhen(chromeForcedOpen, 'right-stage-chrome')

  const openLauncherItem = useCallback(
    (item: RightStageLauncherItem) => {
      if (item.id === 'employee-chat') {
        setAddMenuOpen(false)
        setPickWorkflowOpen(false)
        setPickAgentAppOpen(false)
        // 没角色列表时别开空选择器——走 onOpen（功能页会跳主对话兑现）
        if (!employeeChatRoles.length) {
          item.onOpen()
          return
        }
        setPickEmployeeOpen(true)
        return
      }
      if (item.id === 'workflow') {
        setAddMenuOpen(false)
        setPickEmployeeOpen(false)
        setPickAgentAppOpen(false)
        // 有 onPickWorkflow 时进选择器（可看运行中/最近）；否则回落旧直开。
        if (onPickWorkflow) {
          setPickWorkflowOpen(true)
          return
        }
      }
      if (item.id === 'agent-app') {
        setAddMenuOpen(false)
        setPickEmployeeOpen(false)
        setPickWorkflowOpen(false)
        // 有 onPickAgentApp 时进选择器（选应用）；否则回落旧直开回调。
        if (onPickAgentApp) {
          setPickAgentAppOpen(true)
          return
        }
      }
      setPickEmployeeOpen(false)
      setPickWorkflowOpen(false)
      setPickAgentAppOpen(false)
      item.onOpen()
    },
    [onPickWorkflow, onPickAgentApp, employeeChatRoles.length],
  )

  const pickEmployeeRole = useCallback(
    (role: RightStageEmployeeChatOption) => {
      setPickEmployeeOpen(false)
      onPickEmployeeChat?.(role)
    },
    [onPickEmployeeChat],
  )

  const pickWorkflowTask = useCallback(
    (opt: RightStageWorkflowPickOption) => {
      setPickWorkflowOpen(false)
      onPickWorkflow?.(opt)
    },
    [onPickWorkflow],
  )

  const pickAgentApp = useCallback(
    (appId: string) => {
      setPickAgentAppOpen(false)
      onPickAgentApp?.(appId)
    },
    [onPickAgentApp],
  )

  const workflowPickList = (
    <RightStageWorkflowPickList
      currentTaskId={sessionWorkflowTaskId}
      onPick={pickWorkflowTask}
    />
  )

  const agentAppPickList = <RightStageAgentAppPickList onPick={pickAgentApp} />

  const employeePickList = (
    <div className="react-chat-stage-open-tab-list" role="listbox" aria-label="选择 BOT">
      {employeeChatRoles.length ? (
        employeeChatRoles.map((role) => {
          const code = String(role.agent_code || '').trim()
          if (!code) return null
          const title =
            String(role.agent_name || '').trim() ||
            String(role.role_name || '').trim() ||
            code
          const sub = String(role.role_name || '').trim()
          return (
            <button
              key={code}
              type="button"
              role="option"
              data-side-pane-employee-pick={code}
              className="react-chat-stage-open-tab-button"
              onClick={() => pickEmployeeRole(role)}
            >
              <span className="react-chat-stage-launcher-avatar shrink-0" aria-hidden>
                <EmployeeStageAvatar agentCode={code} title={title} size={16} />
              </span>
              <span className="min-w-0 flex-1 truncate text-left">
                <span className="block truncate">{title}</span>
                {sub && sub !== title ? (
                  <span className="block truncate text-[11px] text-foreground-subtlest">{sub}</span>
                ) : null}
              </span>
            </button>
          )
        })
      ) : (
        <div className="px-3 py-6 text-center text-ui-sm text-foreground-subtlest">
          暂无可用 BOT，请先在 BOT 页添加
        </div>
      )}
    </div>
  )

  const visibleActiveKey = useMemo(() => {
    if (activeKey && tabs.some((t) => tabKeyOf(t) === activeKey)) return activeKey
    return tabs.length ? tabKeyOf(tabs[tabs.length - 1]) : null
  }, [activeKey, tabs])

  const draggingTab = useMemo(
    () => (draggingKey ? tabs.find((t) => tabKeyOf(t) === draggingKey) ?? null : null),
    [draggingKey, tabs],
  )

  // 【self-evolution-bot · 2026-11-23 · 第128轮 · 模型:deepseek-v4.1-flash】
  // 改了什么：把「agent_code → 岗位中文名」映射提到组件层只算一次。
  // 为什么：先前是写在 `tabs.map()` 里，**每个签各建一份**对象；右栏多开 8 个签
  //   就是同一次渲染里 reduce 8 遍、产生 8 份临时对象。签数越多越贵，且没有意义
  //   （输入完全相同）。
  // 判据：`employeeChatRoles` 引用不变时不重算（useMemo 依赖就是它）。
  const agentLabelMap = useMemo<Record<string, string>>(() => {
    return employeeChatRoles.reduce<Record<string, string>>((m, r) => {
      const code = String(r.agent_code || '').trim()
      // 岗位中文名优先取 role_name，其次 agent_name；都没有就不登记，
      // 让 describeOpenedBy 退回裸 code（宁可显示 code，也不显示空标签）。
      const label = String(r.role_name || r.agent_name || '').trim()
      if (code && label) m[code] = label
      return m
    }, {})
  }, [employeeChatRoles])

  const isOverflowing = resolveStageTabsOverflow({
    addButtonWidth: 28,
    tabCount: tabs.length,
    viewportWidth,
    ...(tabMinWidthPx > 0 ? { tabMinWidthPx } : {}),
  })
  const overflowEdges = resolveStageTabsOverflowEdges({
    isOverflowing,
    scrollLeft: viewportRef.current?.scrollLeft ?? 0,
    maxScrollLeft: Math.max(
      0,
      (viewportRef.current?.scrollWidth ?? 0) - (viewportRef.current?.clientWidth ?? 0),
    ),
  })

  const measureViewport = useCallback(() => {
    const el = viewportRef.current
    if (!el) return
    setViewportWidth(Math.round(el.clientWidth))
    // 实测签的真实收缩下限（rem → px 会随宿主根字号伸缩，不能按 16px 假定）。
    const chip = el.querySelector<HTMLElement>('[data-side-pane-tab-id]')
    if (chip) {
      const raw = Number.parseFloat(getComputedStyle(chip).minWidth)
      if (Number.isFinite(raw) && raw > 0) setTabMinWidthPx(Math.round(raw))
    }
  }, [])

  useEffect(() => {
    measureViewport()
    const el = viewportRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => measureViewport())
    ro.observe(el)
    return () => ro.disconnect()
  }, [measureViewport, tabs.length])

  const handleDragStart = useCallback((event: DragStartEvent) => {
    setDraggingKey(String(event.active.id))
  }, [])

  const handleDragEnd = useCallback(
    (event: DragEndEvent) => {
      setDraggingKey(null)
      const { active, over } = event
      if (!over || active.id === over.id) return
      onReorderTab(String(active.id), String(over.id))
    },
    [onReorderTab],
  )

  const renderTabBody = useCallback(
    (tab: RightStageSurface) => {
      const key = tabKeyOf(tab)
      const active = key === visibleActiveKey
      const kind = normalizeRightStageKind(tab.kind)
      const forceMount = FORCE_MOUNT_KINDS.has(kind)
      if (!active && !forceMount) return null

      const def = getRightStageKind(kind)
      const body = def
        ? def.render({ surface: tab, onClose: () => onCloseTab(key), active })
        : renderContent?.(tab) ?? <UnknownStageKind kind={kind} />

      return (
        <RightStageTabActiveProvider key={key} active={!!active}>
          <div
            role="tabpanel"
            hidden={!active}
            className={`react-chat-right-stage-body${active ? ' is-active' : ''}`}
            data-stage-kind={kind}
            data-stage-tab={key}
          >
            {body}
          </div>
        </RightStageTabActiveProvider>
      )
    },
    [onCloseTab, renderContent, visibleActiveKey],
  )

  // 换装 ZCode：尾部收起钮 = WorkspaceSidePaneToggleButton 同款（ghost + PanelRightClose）。
  // 带「收起」文案，避免首页影院 FAB「缩小」抢视觉后用户找不到关栏入口。
  const collapseButton = (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      className="gap-1 px-2 text-foreground hover:bg-hover hover:text-foreground"
      data-tauri-no-drag
      title="收起右侧面板"
      aria-label="收起右侧面板"
      onClick={onCollapse}
    >
      <PanelRightCloseIcon className="size-4" />
      <span className="text-ui-sm">收起</span>
    </Button>
  )

  const addTabMenu = (
    <Popover open={addMenuOpen} onOpenChange={setAddMenuOpen}>
      <PopoverTrigger asChild>
        {/* 换装 ZCode：同 SidePaneTabOverview 触发器（ghost icon-md）。 */}
        <Button
          type="button"
          variant="ghost"
          size="icon-md"
          className={`shrink-0 text-foreground-subtle hover:bg-hover hover:text-foreground${addMenuOpen ? ' bg-hover text-foreground' : ''}`}
          data-tauri-no-drag
          data-side-pane-add-tab=""
          title="打开新标签"
          aria-label="打开新标签"
          aria-haspopup="menu"
          aria-expanded={addMenuOpen}
        >
          <PlusIcon className="size-4" aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        className="react-chat-stage-popover w-56 p-1"
        data-tauri-no-drag
      >
        <div className="flex flex-col gap-0.5" role="menu">
          {launcherItems.map((item) => {
            const Icon = item.icon
            return (
              <button
                key={item.id}
                type="button"
                role="menuitem"
                data-side-pane-add-item={item.id}
                className="react-chat-stage-add-item"
                onClick={() => openLauncherItem(item)}
              >
                {item.iconNode ? (
                  <span className="react-chat-stage-launcher-avatar shrink-0" aria-hidden>
                    {item.iconNode}
                  </span>
                ) : (
                  <Icon className="size-4 shrink-0 opacity-70" aria-hidden />
                )}
                <span className="min-w-0 flex-1 truncate text-left">{item.label}</span>
              </button>
            )
          })}
        </div>
      </PopoverContent>
    </Popover>
  )

  // 首页不画顶栏收起钮：折叠只走聊天顶栏的 PanelRight（与 ZCode 一致）。
  const openTabLauncher = (
    <div className="react-chat-stage-open-tab-shell">
      <div className="react-chat-stage-open-tab-body">
        <div className="react-chat-stage-open-tab-content">
          {pickEmployeeOpen ? (
            <>
              <div className="react-chat-stage-open-tab-copy">
                <button
                  type="button"
                  className="mb-2 inline-flex items-center gap-1 text-ui-sm text-foreground-subtle hover:text-foreground"
                  onClick={() => setPickEmployeeOpen(false)}
                >
                  <ChevronLeftIcon className="size-3.5" aria-hidden />
                  返回
                </button>
                <h2 className="react-chat-stage-open-tab-title">选择 BOT</h2>
                <p className="react-chat-stage-open-tab-desc">在右侧打开与该 BOT 的对话标签。</p>
              </div>
              {employeePickList}
            </>
          ) : pickWorkflowOpen ? (
            <>
              <div className="react-chat-stage-open-tab-copy">
                <button
                  type="button"
                  className="mb-2 inline-flex items-center gap-1 text-ui-sm text-foreground-subtle hover:text-foreground"
                  onClick={() => setPickWorkflowOpen(false)}
                >
                  <ChevronLeftIcon className="size-3.5" aria-hidden />
                  返回
                </button>
                  <h2 className="react-chat-stage-open-tab-title">选择工作流</h2>
                  <p className="react-chat-stage-open-tab-desc">
                    用下拉框选 App，再选一次运行；可输入名称搜索。
                  </p>
              </div>
              {workflowPickList}
            </>
          ) : pickAgentAppOpen ? (
            <>
              <div className="react-chat-stage-open-tab-copy">
                <button
                  type="button"
                  className="mb-2 inline-flex items-center gap-1 text-ui-sm text-foreground-subtle hover:text-foreground"
                  onClick={() => setPickAgentAppOpen(false)}
                >
                  <ChevronLeftIcon className="size-3.5" aria-hidden />
                  返回
                </button>
                <h2 className="react-chat-stage-open-tab-title">选择 Agent 应用</h2>
                <p className="react-chat-stage-open-tab-desc">
                  选一个已安装的 Agent 应用，在右侧打开。
                </p>
              </div>
              {agentAppPickList}
            </>
          ) : (
            <>
              <div className="react-chat-stage-open-tab-copy">
                <h2 className="react-chat-stage-open-tab-title">打开标签</h2>
                <p className="react-chat-stage-open-tab-desc">
                  在右侧查看浏览器、工作区文件、工作流，或与员工对话。
                </p>
              </div>
              <div className="react-chat-stage-open-tab-list">
                {launcherItems.map((item) => {
                  const Icon = item.icon
                  return (
                    <button
                      key={item.id}
                      type="button"
                      data-side-pane-open-tab-item={item.id}
                      className="react-chat-stage-open-tab-button"
                      onClick={() => openLauncherItem(item)}
                    >
                      {item.iconNode ? (
                        <span className="react-chat-stage-launcher-avatar shrink-0" aria-hidden>
                          {item.iconNode}
                        </span>
                      ) : (
                        <Icon className="size-4 shrink-0 opacity-70" aria-hidden />
                      )}
                      <span className="min-w-0 flex-1 truncate text-left">{item.label}</span>
                    </button>
                  )
                })}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  )

  if (tabs.length === 0) {
    return (
      <aside
        className="zcode-bridge-root react-chat-right-stage-panel react-chat-right-stage-shell"
        role="region"
        aria-label="右侧面板"
      >
        {openTabLauncher}
      </aside>
    )
  }

  return (
    <aside
      className="zcode-bridge-root react-chat-right-stage-panel react-chat-right-stage-shell relative"
      role="region"
      aria-label="右侧面板"
    >
      {/* 标签条兼窗口拖拽区：空白处拖窗；tab/按钮各自 data-tauri-no-drag */}
      <div
        className={`react-chat-stage-chrome${chromeForcedOpen ? ' is-open' : ''}`}
        data-tauri-drag-region=""
        onDoubleClick={(e) => {
          if ((e.target as HTMLElement).closest('[data-tauri-no-drag],button,a,[role="tab"]')) return
          void import('@tauri-apps/api/window').then(({ getCurrentWindow }) =>
            void getCurrentWindow().toggleMaximize(),
          )
        }}
      >
        <div className="react-chat-stage-tabs" role="tablist" aria-label="右侧标签">
          <Popover open={overviewOpen} onOpenChange={setOverviewOpen}>
            <PopoverTrigger asChild>
              {/* 换装 ZCode：同 SidePaneTabOverview 触发器（ghost icon-md + ChevronsDown）。 */}
              <Button
                type="button"
                variant="ghost"
                size="icon-md"
                className={`shrink-0 text-foreground-subtle hover:bg-hover hover:text-foreground${overviewOpen ? ' bg-hover text-foreground' : ''}`}
                data-tauri-no-drag
                title="搜索标签页"
                aria-label="搜索标签页"
                aria-haspopup="dialog"
                aria-expanded={overviewOpen}
              >
                <ChevronsDownIcon className="size-4" />
              </Button>
            </PopoverTrigger>
            <PopoverContent
              align="start"
              className="react-chat-stage-popover w-72 p-2"
              data-tauri-no-drag
            >
              <RightStageTabOverview
                tabs={tabs}
                activeKey={visibleActiveKey}
                recentClosed={recentClosed}
                agentLabelMap={agentLabelMap}
                onActivateTab={(key) => {
                  onActivateTab(key)
                  setOverviewOpen(false)
                }}
                onCloseTab={onCloseTab}
                onReopenClosedTab={(key) => {
                  onReopenClosedTab(key)
                  setOverviewOpen(false)
                }}
              />
            </PopoverContent>
          </Popover>

          <div
            ref={viewportRef}
            className="react-chat-stage-tabs-viewport"
            data-tab-count={tabs.length}
            data-overflow-left={overflowEdges.left ? 'true' : undefined}
            data-overflow-right={overflowEdges.right ? 'true' : undefined}
            onScroll={measureViewport}
          >
            <DndContext
              sensors={sensors}
              collisionDetection={closestCenter}
              onDragStart={handleDragStart}
              onDragEnd={handleDragEnd}
              onDragCancel={() => setDraggingKey(null)}
            >
              <SortableContext items={tabs.map(tabKeyOf)} strategy={horizontalListSortingStrategy}>
                {tabs.map((tab) => (
                  <StageTabChip
                    key={tabKeyOf(tab)}
                    tab={tab}
                    alone={tabs.length === 1}
                    active={tabKeyOf(tab) === visibleActiveKey}
                    agentLabelMap={agentLabelMap}
                    onActivate={onActivateTab}
                    onClose={onCloseTab}
                    onContextMenu={openTabContextMenu}
                  />
                ))}
              </SortableContext>
              {!isOverflowing ? addTabMenu : null}
              <DragOverlay dropAnimation={null}>
                {draggingTab ? (
                  <div
                    className={cn(
                      'relative inline-flex items-center gap-1',
                      '!h-7 min-w-15 max-w-52 justify-start overflow-hidden rounded-md px-1.5 pr-2 text-ui-base font-medium whitespace-nowrap',
                      '!rounded-lg bg-selected text-foreground cursor-grabbing shadow-md',
                    )}
                    data-tauri-no-drag
                  >
                    <span className="flex size-4 shrink-0 items-center justify-center">
                      <KindTabIcon
                        kind={normalizeRightStageKind(draggingTab.kind)}
                        faviconUrl={
                          normalizeRightStageKind(draggingTab.kind) === 'browser'
                            ? String(draggingTab.data?.faviconUrl || '')
                            : ''
                        }
                        agentCode={(() => {
                          const dk = normalizeRightStageKind(draggingTab.kind)
                          if (dk === 'employeeProcess') {
                            return (
                              String(
                                draggingTab.data?.agentCode ||
                                  draggingTab.data?.agent_code ||
                                  '',
                              ).trim() || undefined
                            )
                          }
                          if (dk === 'shell-page') {
                            return (
                              String(
                                draggingTab.data?.agentCode ||
                                  draggingTab.data?.agent_code ||
                                  '',
                              ).trim() ||
                              agentCodeFromShellPagePath(
                                String(draggingTab.data?.path || draggingTab.data?.route || ''),
                              ) ||
                              undefined
                            )
                          }
                          return undefined
                        })()}
                        agentTitle={(() => {
                          const dk = normalizeRightStageKind(draggingTab.kind)
                          if (dk !== 'employeeProcess' && dk !== 'shell-page') return undefined
                          return (
                            String(
                              draggingTab.data?.roleName ||
                                draggingTab.data?.entityLabel ||
                                draggingTab.data?.title ||
                                tabTitleOf(draggingTab) ||
                                '',
                            ).trim() || undefined
                          )
                        })()}
                      />
                    </span>
                    <span
                      data-side-pane-tab-title=""
                      className="shrink-0 whitespace-nowrap"
                    >
                      {tabTitleOf(draggingTab)}
                    </span>
                  </div>
                ) : null}
              </DragOverlay>
            </DndContext>
          </div>

          {/* WebView2：拖区须标在实际被点中的节点上；标签右侧整段空白拖整窗 */}
          <div
            className="react-chat-stage-tabs-drag-gap"
            aria-hidden="true"
            title="拖动窗口"
            {...TAURI_HEADER_CELL_DRAG_PROPS}
          />

          <div className="react-chat-stage-tabs-tail" data-tauri-no-drag="">
            {isOverflowing ? addTabMenu : null}
            {collapseButton}
          </div>
        </div>
      </div>

      <div className="react-chat-right-stage-bodies">{tabs.map(renderTabBody)}</div>

      {pickEmployeeOpen ? (
        <div
          className="absolute inset-0 z-[40] flex flex-col bg-card/95 backdrop-blur-sm"
          role="dialog"
          aria-label="选择 BOT"
          data-tauri-no-drag
        >
          <div className="react-chat-stage-open-tab-shell flex min-h-0 flex-1 flex-col">
            <div className="react-chat-stage-open-tab-body min-h-0 flex-1 overflow-auto">
              <div className="react-chat-stage-open-tab-content">
                <div className="react-chat-stage-open-tab-copy">
                  <button
                    type="button"
                    className="mb-2 inline-flex items-center gap-1 text-ui-sm text-foreground-subtle hover:text-foreground"
                    onClick={() => setPickEmployeeOpen(false)}
                  >
                    <ChevronLeftIcon className="size-3.5" aria-hidden />
                    取消
                  </button>
                  <h2 className="react-chat-stage-open-tab-title">选择 BOT</h2>
                  <p className="react-chat-stage-open-tab-desc">在右侧打开与该 BOT 的对话标签。</p>
                </div>
                {employeePickList}
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {pickWorkflowOpen ? (
        <div
          className="absolute inset-0 z-[40] flex flex-col bg-card/95 backdrop-blur-sm"
          role="dialog"
          aria-label="选择工作流"
          data-tauri-no-drag
        >
          <div className="react-chat-stage-open-tab-shell flex min-h-0 flex-1 flex-col">
            <div className="react-chat-stage-open-tab-body min-h-0 flex-1 overflow-auto">
              <div className="react-chat-stage-open-tab-content">
                <div className="react-chat-stage-open-tab-copy">
                  <button
                    type="button"
                    className="mb-2 inline-flex items-center gap-1 text-ui-sm text-foreground-subtle hover:text-foreground"
                    onClick={() => setPickWorkflowOpen(false)}
                  >
                    <ChevronLeftIcon className="size-3.5" aria-hidden />
                    取消
                  </button>
                  <h2 className="react-chat-stage-open-tab-title">选择工作流</h2>
                  <p className="react-chat-stage-open-tab-desc">
                    用下拉框选 App，再选一次运行；可输入名称搜索。
                  </p>
                </div>
                {workflowPickList}
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {pickAgentAppOpen ? (
        <div
          className="absolute inset-0 z-[40] flex flex-col bg-card/95 backdrop-blur-sm"
          role="dialog"
          aria-label="选择 Agent 应用"
          data-tauri-no-drag
        >
          <div className="react-chat-stage-open-tab-shell flex min-h-0 flex-1 flex-col">
            <div className="react-chat-stage-open-tab-body min-h-0 flex-1 overflow-auto">
              <div className="react-chat-stage-open-tab-content">
                <div className="react-chat-stage-open-tab-copy">
                  <button
                    type="button"
                    className="mb-2 inline-flex items-center gap-1 text-ui-sm text-foreground-subtle hover:text-foreground"
                    onClick={() => setPickAgentAppOpen(false)}
                  >
                    <ChevronLeftIcon className="size-3.5" aria-hidden />
                    取消
                  </button>
                  <h2 className="react-chat-stage-open-tab-title">选择 Agent 应用</h2>
                  <p className="react-chat-stage-open-tab-desc">
                    选一个已安装的 Agent 应用，在右侧打开。
                  </p>
                </div>
                {agentAppPickList}
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {tabCtx && typeof document !== 'undefined'
        ? createPortal(
            <div
              className="react-chat-stage-tab-context-menu"
              data-tauri-no-drag
              style={{ left: tabCtx.x, top: tabCtx.y }}
              onMouseDown={(e) => e.stopPropagation()}
              role="menu"
            >
              <button
                type="button"
                role="menuitem"
                className="react-chat-stage-tab-context-menu-item"
                onClick={() => {
                  onCloseTab(tabCtx.key)
                  setTabCtx(null)
                }}
              >
                关闭标签
              </button>
              <button
                type="button"
                role="menuitem"
                className="react-chat-stage-tab-context-menu-item"
                disabled={!onCloseOtherTabs || tabs.length <= 1}
                onClick={() => {
                  onCloseOtherTabs?.(tabCtx.key)
                  setTabCtx(null)
                }}
              >
                关闭其他标签
              </button>
              <button
                type="button"
                role="menuitem"
                className="react-chat-stage-tab-context-menu-item"
                disabled={!onCloseAllTabs || tabs.length === 0}
                onClick={() => {
                  onCloseAllTabs?.()
                  setTabCtx(null)
                }}
              >
                关闭全部标签
              </button>
            </div>,
            document.body,
          )
        : null}
    </aside>
  )
})

/** 默认启动项工厂：ChatApp 注入真实 open 回调。 */
export function buildDefaultRightStageLauncherItems(handlers: {
  onOpenXiaomi?: () => void
  /** 点「员工对话」进选择器；实际开签由 RightStagePanel.onPickEmployeeChat 完成。 */
  onOpenEmployeeChat?: () => void
  onOpenBrowser: () => void
  onOpenWorkspace: () => void
  /** ZCode 对齐：打开交互式工作区终端。 */
  onOpenTerminal?: () => void
  onOpenWorkflow: () => void
  onOpenMindMap?: () => void
  mindMapEnabled?: boolean
  onOpenSummary?: () => void
  /**
   * 点「Agent 应用」进选择器；实际开签由 RightStagePanel.onPickAgentApp 完成。
   * 缺省则该入口不出现。
   */
  onOpenAgentApp?: () => void
}): RightStageLauncherItem[] {
  const items: RightStageLauncherItem[] = []
  if (handlers.onOpenXiaomi) {
    items.push({
      id: 'xiaomi',
      label: '小V',
      description: '全局助手',
      icon: BotIcon,
      iconNode: <XiaomiStageAvatar size={16} />,
      onOpen: handlers.onOpenXiaomi,
    })
  }
  if (handlers.onOpenEmployeeChat) {
    items.push({
      id: 'employee-chat',
      label: 'BOT 对话',
      description: '选员工开聊',
      icon: UsersIcon,
      onOpen: handlers.onOpenEmployeeChat,
    })
  }
  items.push(
    {
      id: 'browser',
      label: '浏览器',
      icon: GlobeIcon,
      onOpen: handlers.onOpenBrowser,
    },
    {
      id: 'workspace',
      label: '工作区文件',
      icon: FolderIcon,
      onOpen: handlers.onOpenWorkspace,
    },
  )
  if (handlers.onOpenTerminal) {
    items.push({
      id: 'terminal',
      label: '终端',
      description: '打开交互式终端',
      icon: SquareTerminalIcon,
      onOpen: handlers.onOpenTerminal,
    })
  }
  items.push({
    id: 'workflow',
    label: '工作流',
    description: '下拉选 App / 运行',
    icon: WorkflowIcon,
    onOpen: handlers.onOpenWorkflow,
  })
  if (handlers.onOpenSummary) {
    items.push({
      id: 'summary',
      label: '摘要',
      icon: PanelRightIcon,
      onOpen: handlers.onOpenSummary,
    })
  }
  if (handlers.mindMapEnabled && handlers.onOpenMindMap) {
    items.push({
      id: 'mind-map',
      label: '思维导图',
      icon: NetworkIcon,
      onOpen: handlers.onOpenMindMap,
    })
  }
  if (handlers.onOpenAgentApp) {
    items.push({
      id: 'agent-app',
      label: 'Agent 应用',
      description: '选已安装的应用',
      icon: PuzzleIcon,
      onOpen: handlers.onOpenAgentApp,
    })
  }
  return items
}
