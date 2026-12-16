/**
 * 滚动权仲裁器（纯函数，无 React / 无定时器）。
 *
 * 【self-evolution-bot · 2026-12-16 · 第152轮 · 模型:glm-5.4】
 * 为什么要有这个文件：ConversationTimeline 曾有 21 个滚动写入点、3 个 TTL 时间闸
 * （layoutScrollGuardUntilRef / remountMeasureGuardUntilRef / programmaticScrollUntilRef），
 * 每个写入点各自用「多少毫秒内别动」猜对方在干什么。TTL 的假设是「X 毫秒内不会发生
 * 别的事」，而流式测高、历史前插、切会话恰好全在这 X 毫秒内发生——所以修一个跳另一个。
 *
 * 这里只保留两条**已经接线、可被证伪**的因果规则，不含任何时间：
 *   1) 代际（epoch）：异步回调必须携带「发起时」捕获的 epoch；与当前代际不符 → 作废。
 *      切会话时 epoch+1，旧会话的目录补拉 / 测高 / 恢复回调再回来就写不进新会话。
 *   2) 用户闩（userAway）：用户闩已经上滚读历史时，非用户主动的重新定位一律拒绝。
 *      back-to-bottom 是唯一例外（「回到底部」按钮必须永远有效）。
 *
 * 刻意不做的两件事（都试过，复算无效已当场撤销，别再加回来）：
 *   - 数值优先级表：用户滚回底部后 owner=user，数值规则会把流式跟底永久拒绝＝废掉跟底；
 *   - 「瞬态 owner 挡 follow-stream」：navigate/restore/prepend-anchor 从未被赋为 owner，
 *     该分支在现网不可达；且它的生命周期必须靠「同一 commit」这种帧级信号界定，
 *     用优先级表达不了。真正要解的前插/跟底互殴，根因是窗回缩（两个游标拉同一份历史），
 *     不是优先级。
 */

/** 已接线的滚动意图。新增意图必须同时接进 decideScrollWrite 的调用点，否则不要加。 */
export type ScrollIntent = "back-to-bottom" | "follow-stream";

/** 已接线的滚动写入意图。新增值必须同时接进 decideScrollWrite 的调用点，否则不要加。 */
export type ScrollWriteIntent = ScrollIntent | "prepend-anchor" | "restore";

/** 仲裁所需的当前状态。全部由调用方从实时 ref 读出，仲裁器自己不持有状态。 */
export interface ScrollAuthoritySnapshot {
  /** 当前会话代际；切会话时 +1。 */
  epoch: number;
  /** 用户已上滚读历史（持久闩，只有真实回底才解除）。 */
  userAway: boolean;
}

/**
 * 一次滚动写入的申请。epoch 必须是「发起时」捕获的值，不能现读。
 * intent 是真实存在的写入路径：贴底漏斗 / prepend 平移 / 记忆恢复。
 */
export interface ScrollWriteRequest {
  intent: ScrollWriteIntent;
  epoch: number;
}

export type ScrollWriteDenyReason = "stale-epoch" | "user-owns";

export type ScrollWriteDecision =
  | { allowed: true }
  | { allowed: false; reason: ScrollWriteDenyReason };

/**
 * 裁决一次滚动写入是否放行。
 *
 * 判定顺序刻意固定：先代际、再用户闩。
 * 代际放最前是因为「过期回调」连「用户是否上滚」都不该再读——它读的是旧会话的几何。
 *
 * 用户闩只拦「非用户主动的重新定位」：
 *   - back-to-bottom：用户点了「回到底部」，永远放行；
 *   - prepend-anchor：这是**补偿**用户正在读的位置（前插后把视口平移回原处），
 *     不是重新定位。拦掉它才是缺陷——用户上滚读历史时触发 loadOlder 前插，
 *     视口必须跟着平移，否则阅读位置会被新行顶走。
 *   - restore：切会话后恢复该会话自己的滚动记忆，属于「用户离开前所在的位置」，
 *     不是程序替用户做的决定。
 */
export function decideScrollWrite(
  state: ScrollAuthoritySnapshot,
  request: ScrollWriteRequest,
): ScrollWriteDecision {
  if (request.epoch !== state.epoch) {
    return { allowed: false, reason: "stale-epoch" };
  }
  // 【self-evolution-bot · 2026-12-16 · 第153轮 · 模型:glm-5.4】userInitiated 里的
  // prepend-anchor / restore 是本轮加的：它们是「补偿/恢复用户位置」，不是重新定位。
  // 拦掉 prepend 平移 = 用户上滚读历史触发 loadOlder 后阅读位置被新行顶走（真缺陷）。
  const userInitiated =
    request.intent === "back-to-bottom" ||
    request.intent === "prepend-anchor" ||
    request.intent === "restore";
  if (state.userAway && !userInitiated) {
    return { allowed: false, reason: "user-owns" };
  }
  return { allowed: true };
}

/** 门禁用：统计源码里的 TTL 时间闸数量（新增即视为又加了一个竞态补丁）。 */
export function countTimeGuardSites(source: string): {
  untilRefDeclarations: number;
  nowArithmeticSites: number;
} {
  const untilRefDeclarations = (source.match(/\b\w+UntilRef\s*=\s*useRef/g) ?? []).length;
  const nowArithmeticSites = (
    source.match(/(?:Date|performance)\.now\(\)\s*\+/g) ?? []).length;
  return { untilRefDeclarations, nowArithmeticSites };
}
