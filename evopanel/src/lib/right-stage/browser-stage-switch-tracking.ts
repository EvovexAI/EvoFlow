/**
 * 浏览器「上一激活标签」去重状态（切会话时须清空）。
 *
 * 为什么单独成模块（2026-12-05 第146轮）：
 *   该状态原本只活在 browser-panel-store.ts 里，而 reset 只接在
 *   use-chat-app-controller 一处；小V adopt/release、shell-select-session
 *   等路径直接调 switchRightStageSession 换表，绕过了 reset ——
 *   A/B 都用 browser:primary 时 key 相同会跳过导航，HWND 仍停在 A 的页面
 *   （用户实测「打开浏览器串其他页面」）。
 *   抽成无依赖模块后，切会话公共入口 switchRightStageSession 在换表
 *   **之前**同步清空（restore 换表会同步触发 store 订阅者，晚一步=没清）。
 */
let lastActiveBrowserKey = ''

export function getLastActiveBrowserKey(): string {
  return lastActiveBrowserKey
}

export function setLastActiveBrowserKey(key: string): void {
  lastActiveBrowserKey = String(key || '')
}

/** 切会话时清空「上一激活浏览器 tab」跟踪。 */
export function resetBrowserStageSwitchTracking(): void {
  lastActiveBrowserKey = ''
}
