/**
 * 功能页（知识库/自动化…）上的全局 right-stage：
 * 与 ChatApp 共用 rightStageStore + RightStagePanel，在 #content 旁做真正左右分割。
 * Chat 工作台可见时不渲染（由 ChatApp 挂载）。
 *
 * 只展示小V 等功能页白名单 kind——对话会话签不得串台到知识库/工作流页。
 * 左缘拖宽与主对话共用 chat-layout 偏好（此前功能页只 sync 宽度、无把手）。
 */
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react'
import {
  RightStagePanel,
  buildDefaultRightStageLauncherItems,
  type RightStageEmployeeChatOption,
} from '../components/RightStagePanel.js'
import { PanelResizeHandle } from '../components/PanelResizeHandle.js'
import { useDragResize } from '../hooks/useDragResize.js'
import { rightStageStore } from '../../lib/right-stage/right-stage-store.js'
import { getRightStageKind } from '../../lib/right-stage/right-stage-registry.js'
import { normalizeRightStageKind, type RightStageSurface } from '../../lib/right-stage/right-stage-types.js'
import {
  filterTabsForFunctionalPage,
  resolveFunctionalPageActiveKey,
  tabKeyOfSurface,
} from '../../lib/right-stage/functional-page-right-stage.js'
import {
  getChatHostVisible,
  subscribeChatHostVisible,
} from '../../lib/chat-host-visibility.js'
import {
  applyGlobalRightStageWidthPx,
  clearGlobalRightStageWidthInline,
  resolveSharedRightPanelWidthPx,
  syncGlobalRightStageWidth,
} from '../../lib/right-stage/sync-global-right-stage-width.js'
import {
  clampRightPanelWidth,
  loadChatLayoutPrefs,
  saveChatLayoutPrefs,
} from '../../lib/chat-layout-storage.js'
import { notifyLayoutChromeChanged } from '../../lib/layout-chrome.js'
import { useProactiveRoles } from '../hooks/useProactiveRoles.js'
import { ensureRightStageKindsRegistered } from './register-kinds.js'

/** 未进全局注册表的会话级签：功能页给可读兜底，避免「未注册的 kind」。 */
function renderUnregisteredStageFallback(surface: RightStageSurface): ReactNode {
  const kind = normalizeRightStageKind(surface.kind)
  const title = String(surface.title || kind || '面板').trim() || '面板'
  return (
    <aside className="react-chat-right-stage-panel" role="region" aria-label={title}>
      <div className="flex h-full min-h-0 flex-col items-center justify-center gap-2 px-4 text-center text-ui-sm text-foreground-subtlest">
        <p>「{title}」需在主对话中查看</p>
        <button
          type="button"
          className="btn btn-sm btn-outline"
          onClick={() => {
            try {
              void import('../../router.js').then((m) => m.navigate?.('/chat'))
            } catch {
              /* ignore */
            }
          }}
        >
          打开主对话
        </button>
      </div>
    </aside>
  )
}

ensureRightStageKindsRegistered()

function subscribeStore(cb: () => void) {
  return rightStageStore.subscribe(cb)
}

function getStoreSnapshot() {
  return rightStageStore.getSnapshot()
}

function syncShellSplit(show: boolean) {
  try {
    const mainCol = document.getElementById('main-col')
    const hostEl = document.getElementById('global-right-stage-host')
    mainCol?.classList.toggle('is-global-rs-open', show)
    if (hostEl) {
      if (show) hostEl.removeAttribute('hidden')
      else hostEl.setAttribute('hidden', '')
    }
  } catch {
    /* ignore */
  }
}

export function GlobalRightStageHost() {
  const chatVisible = useSyncExternalStore(
    subscribeChatHostVisible,
    getChatHostVisible,
    () => false,
  )
  const snap = useSyncExternalStore(subscribeStore, getStoreSnapshot, getStoreSnapshot)
  // 与主对话同数据源：功能页「选择 BOT」不能传空数组
  const { proactiveRoles } = useProactiveRoles()
  const employeeChatRoles = useMemo<RightStageEmployeeChatOption[]>(
    () =>
      proactiveRoles.map((r) => ({
        agent_code: String(r.agent_code || '').trim(),
        role_name: String(r.role_name || '').trim() || undefined,
        agent_name: String(r.agent_name || '').trim() || undefined,
        department: String(r.department || '').trim() || undefined,
      })).filter((r) => r.agent_code),
    [proactiveRoles],
  )

  const visibleTabs = useMemo(
    () => filterTabsForFunctionalPage(snap.tabs),
    [snap.tabs],
  )
  const visibleActiveKey = useMemo(
    () => resolveFunctionalPageActiveKey(snap.tabs, snap.activeKey),
    [snap.tabs, snap.activeKey],
  )
  const visibleRecentClosed = useMemo(
    () =>
      (snap.recentClosed || []).filter((e) =>
        filterTabsForFunctionalPage(e?.tab ? [e.tab] : []).length > 0,
      ),
    [snap.recentClosed],
  )

  // 只有白名单签才撑开功能页右栏；对话签留在 store 里，回聊天再看
  const open = !snap.collapsed && visibleTabs.length > 0
  const show = !chatVisible && open

  const [layoutResizeEnabled, setLayoutResizeEnabled] = useState(
    () => typeof window === 'undefined' || !window.matchMedia('(max-width: 768px)').matches,
  )
  const widthPrefRef = useRef<number | null>(loadChatLayoutPrefs().rightPanelWidthPx)
  const [widthPx, setWidthPx] = useState<number | null>(() =>
    typeof window === 'undefined' ? null : resolveSharedRightPanelWidthPx(),
  )

  useEffect(() => {
    if (typeof window === 'undefined') return
    const mq = window.matchMedia('(max-width: 768px)')
    const onChange = () => setLayoutResizeEnabled(!mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  useLayoutEffect(() => {
    syncShellSplit(show)
    if (show) {
      // 与主对话右栏共用布局偏好，避免功能页小V 掉进另一套 CSS fallback
      const px = syncGlobalRightStageWidth({ persistSeed: true })
      widthPrefRef.current = loadChatLayoutPrefs().rightPanelWidthPx ?? px
      setWidthPx(px)
    } else {
      clearGlobalRightStageWidthInline()
    }
    return () => {
      if (show) {
        syncShellSplit(false)
        clearGlobalRightStageWidthInline()
      }
    }
  }, [show])

  // 主列 / 窗口变宽变窄时按「用户意图」重算显示宽（与 useChatLayoutResize 同思路）
  useEffect(() => {
    if (!show || !layoutResizeEnabled || typeof window === 'undefined') return
    const mainCol = document.getElementById('main-col')
    let raf = 0
    const recompute = () => {
      const pref = widthPrefRef.current
      if (pref == null || !Number.isFinite(pref) || pref <= 0) return
      const next = applyGlobalRightStageWidthPx(pref)
      setWidthPx((prev) => (prev == null || Math.abs(prev - next) >= 1 ? next : prev))
    }
    const onResize = () => {
      if (raf) window.cancelAnimationFrame(raf)
      raf = window.requestAnimationFrame(() => {
        raf = 0
        recompute()
      })
    }
    window.addEventListener('resize', onResize)
    let ro: ResizeObserver | null = null
    if (mainCol && typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(onResize)
      ro.observe(mainCol)
    }
    return () => {
      if (raf) window.cancelAnimationFrame(raf)
      window.removeEventListener('resize', onResize)
      ro?.disconnect()
    }
  }, [show, layoutResizeEnabled])

  const onRightPanelDragDelta = useCallback((delta: number) => {
    setWidthPx((prev) => {
      const bodyW =
        document.getElementById('main-col')?.clientWidth ||
        Math.max(320, window.innerWidth || 1280)
      const current = prev ?? resolveSharedRightPanelWidthPx(bodyW)
      const next = clampRightPanelWidth(current - delta, bodyW)
      widthPrefRef.current = next
      applyGlobalRightStageWidthPx(next)
      return next
    })
  }, [])

  const persistWidth = useCallback(() => {
    const prefs = loadChatLayoutPrefs()
    const next = widthPrefRef.current ?? widthPx
    if (next != null && Number.isFinite(next) && next > 0) {
      saveChatLayoutPrefs({ ...prefs, rightPanelWidthPx: next })
    }
    notifyLayoutChromeChanged('global-rs-layout-persist')
    window.setTimeout(() => notifyLayoutChromeChanged('global-rs-layout-settle'), 100)
  }, [widthPx])

  const {
    onPointerDown: onRightPanelResizePointerDown,
    dragging: rightPanelResizeDragging,
  } = useDragResize({
    axis: 'x',
    enabled: show && layoutResizeEnabled,
    onDragDelta: onRightPanelDragDelta,
    onDragEnd: persistWidth,
  })

  const launcherItems = useMemo(
    () =>
      buildDefaultRightStageLauncherItems({
        onOpenXiaomi: () => {
          // 直接写 store，避免 import openXiaomiRightStage → mount 形成环
          rightStageStore.show({
            kind: 'xiaomi',
            id: 'global',
            title: '小V',
            layout: 'narrow',
            data: { globalAssistant: true },
            openedBy: 'user',
            forceExpand: true,
          })
        },
        onOpenEmployeeChat: () => {
          void import('../../lib/right-stage/pending-right-stage-open.js').then((m) =>
            m.navigateChatForRightStage('employee-chat'),
          )
        },
        onOpenBrowser: () => {
          void import('../../lib/browser-panel-store.js')
            .then((m) => {
              m.ensureBrowserStage?.({})
            })
            .catch(() => {})
        },
        onOpenWorkspace: () => {
          void import('../../lib/right-stage/pending-right-stage-open.js').then((m) =>
            m.navigateChatForRightStage('workspace'),
          )
        },
        onOpenTerminal: () => {
          void import('../../lib/right-stage/pending-right-stage-open.js').then((m) =>
            m.navigateChatForRightStage('terminal'),
          )
        },
        onOpenWorkflow: () => {
          void import('../../lib/right-stage/pending-right-stage-open.js').then((m) =>
            m.navigateChatForRightStage('workflow'),
          )
        },
        onOpenSummary: () => {
          void import('../../lib/right-stage/pending-right-stage-open.js').then((m) =>
            m.navigateChatForRightStage('summary'),
          )
        },
        mindMapEnabled: true,
        onOpenMindMap: () => {
          void import('../../lib/right-stage/pending-right-stage-open.js').then((m) =>
            m.navigateChatForRightStage('mind-map'),
          )
        },
        onOpenAgentApp: () => {
          void import('../../lib/right-stage/pending-right-stage-open.js').then((m) =>
            m.navigateChatForRightStage('agent-app'),
          )
        },
      }),
    [],
  )

  const onActivateTab = useCallback((key: string) => {
    rightStageStore.activateTab(key)
  }, [])
  const onCloseTab = useCallback((key: string) => {
    rightStageStore.closeTab(key)
  }, [])
  const onCloseOtherTabs = useCallback((keepKey: string) => {
    // 功能页只关白名单里的「其它」签，避免误关对话会话签
    const snapNow = rightStageStore.getSnapshot()
    for (const t of filterTabsForFunctionalPage(snapNow.tabs)) {
      const k = tabKeyOfSurface(t)
      if (k && k !== keepKey) rightStageStore.closeTab(k)
    }
  }, [])
  const onCloseAllTabs = useCallback(() => {
    const snapNow = rightStageStore.getSnapshot()
    for (const t of filterTabsForFunctionalPage(snapNow.tabs)) {
      rightStageStore.closeTab(tabKeyOfSurface(t))
    }
  }, [])
  const onReorderTab = useCallback((activeId: string, overId: string) => {
    rightStageStore.reorderTab(activeId, overId)
  }, [])
  const onReopenClosedTab = useCallback((key: string) => {
    rightStageStore.reopenClosedTab(key)
  }, [])
  const onCollapse = useCallback(() => {
    rightStageStore.collapse()
  }, [])

  const onPickEmployeeChat = useCallback((role: RightStageEmployeeChatOption) => {
    const code = String(role.agent_code || '').trim()
    if (!code) return
    const roleName =
      String(role.agent_name || '').trim() ||
      String(role.role_name || '').trim() ||
      code
    void import('../../lib/right-stage/open-employee-process-stage.js').then((m) => {
      m.openEmployeeProcessInRightStage(
        {
          taskId: `live:${code}`,
          agentCode: code,
          roleName,
          title: roleName,
          busy: false,
        },
        {
          layout: 'wide',
          forceExpand: true,
        },
      )
    })
  }, [])

  const renderContent = useCallback((surface: RightStageSurface) => {
    // 注册表已覆盖的 kind 不会走到这里；此处只兜未注册的会话级签
    if (getRightStageKind(normalizeRightStageKind(surface.kind))) return null
    return renderUnregisteredStageFallback(surface)
  }, [])

  if (!show) return null

  return (
    <>
      {layoutResizeEnabled ? (
        <PanelResizeHandle
          direction="vertical"
          label="拖动调整右侧面板宽度"
          dragging={rightPanelResizeDragging}
          onPointerDown={onRightPanelResizePointerDown}
        />
      ) : null}
      <RightStagePanel
        tabs={visibleTabs}
        activeKey={visibleActiveKey}
        recentClosed={visibleRecentClosed}
        onActivateTab={onActivateTab}
        onCloseTab={onCloseTab}
        onCloseOtherTabs={onCloseOtherTabs}
        onCloseAllTabs={onCloseAllTabs}
        onReorderTab={onReorderTab}
        onReopenClosedTab={onReopenClosedTab}
        onCollapse={onCollapse}
        launcherItems={launcherItems}
        employeeChatRoles={employeeChatRoles}
        onPickEmployeeChat={onPickEmployeeChat}
        renderContent={renderContent}
      />
    </>
  )
}
