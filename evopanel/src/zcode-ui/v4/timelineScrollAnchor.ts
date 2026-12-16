// 虚拟滚动核心：v4 timeline 底部锚定状态机（纯函数，无 DOM/React 依赖）。
//
// 语义（scrollAnchor）：
// - 用户位于底部 → following=true，新内容（新行 / 流式 delta / 测高变化）自动贴底；
// - 用户上滚离底 → following=false，流式增量不得拉回阅读位置，出现「回到底部」按钮；
// - 用户手动滚回底部（或点按钮）→ 恢复跟随。
//
// following 表达用户滚动权，不是瞬时几何快照：只有真实用户滚动输入可以改变它；
// 程序化贴底、terminal 折叠和 virtualizer 测高补偿产生的 scroll 事件只更新几何账目。
//

/** 离底判定容差：小于该距离视为「在底部」。取值覆盖亚像素滚动与最后一行 padding。 */
const BOTTOM_ANCHOR_EPSILON_PX = 48;

interface TimelineScrollMetrics {
  /** 滚动容器 scrollTop。 */
  scrollTop: number;
  /** 滚动容器可视高度（clientHeight）。 */
  viewportHeight: number;
  /** 内容总高度（scrollHeight）。 */
  contentHeight: number;
}

/** 距底部的剩余可滚动距离（内容不足一屏时为 0）。 */
export function distanceToBottom(metrics: TimelineScrollMetrics): number {
  return Math.max(0, metrics.contentHeight - metrics.viewportHeight - metrics.scrollTop);
}

export function isAtBottom(
  metrics: TimelineScrollMetrics,
  epsilonPx: number = BOTTOM_ANCHOR_EPSILON_PX,
): boolean {
  return distanceToBottom(metrics) <= epsilonPx;
}

/**
 * scroll 事件后的跟随态。规则：落点在底部 ⇔ 跟随。
 * 覆盖三种来源且无需区分：用户上滚（离底 → 解除）、用户滚回（贴底 → 恢复）、
 * 程序化贴底（落点即底部 → 保持）。
 */
function nextFollowingAfterScroll(
  metrics: TimelineScrollMetrics,
  epsilonPx: number = BOTTOM_ANCHOR_EPSILON_PX,
): boolean {
  return isAtBottom(metrics, epsilonPx);
}

type TimelineScrollEventSource = "user" | "programmatic" | "layout";

/**
 * scroll 事件后的滚动权裁决。布局/程序化 scroll 不得改变用户意图；只有用户输入
 * 才按最终落点决定是否跟随。
 *
 * 上滚意图优先于瞬时几何：虚高估矮 / 未测高 turn 换入时 scrollHeight 会短暂塌缩，
 * 浏览器把 scrollTop 钳到「看似贴底」。若此时仍按 isAtBottom 恢复跟随，随后测高
 * 撑高 + stickToBottom 会把用户从历史拽回底部（结束态上滚最常见）。
 *
 * 已解除跟随后：intent=none 的「假贴底」不得自动恢复；只有向底部的用户输入
 * （wheel/键盘 towardBottom，或拖动滚动条 unknown）在真贴底时才恢复。
 */
export function resolveFollowingAfterScroll(input: {
  following: boolean;
  metrics: TimelineScrollMetrics;
  source: TimelineScrollEventSource;
  /** 与 capture 层登记的 wheel/touch/keyboard 意图对齐；省略时只看落点。 */
  userScrollIntent?: TimelineUserScrollIntent;
  epsilonPx?: number;
}): boolean {
  if (input.source !== "user") return input.following;
  const intent = input.userScrollIntent ?? "unknown";
  if (intent === "awayFromBottom") return false;
  if (!input.following && intent === "none") return false;
  return nextFollowingAfterScroll(input.metrics, input.epsilonPx);
}

/**
 * 内容变化（新行追加 / 流式 delta 撑高 / 动态测高修正）后的动作：
 * 跟随中 → 贴底；已解除 → 保持阅读位置（绝不拉回）。
 */
export function anchorActionAfterContentChange(
  following: boolean,
  contentWidthChanging: boolean = false,
): "stickToBottom" | "hold" {
  return following && !contentWidthChanging ? "stickToBottom" : "hold";
}

/** 已贴底判定：亚像素 + 最后一行 padding；与 ResizeObserver 的 gap≤2 对齐。 */
const STICK_WRITE_BOTTOM_EPSILON_PX = 2;

/**
 * 内容高度骤降超过该值时拒写 scrollTop（防钳到 top≈0 半屏白）。
 * 更小的塌高由「已贴底且未长高」分支覆盖，避免 idle h±133 仍 !JUMP。
 */
export const STICK_SHRINK_SKIP_PX = 400;

/**
 * 跟底假跟随（钳到顶/中部）与流式真跟底的分界。
 * 流式常漏几帧 → gap 累积到一两百；若按「gap > growth+48」拒写，会越拒越漂
 * （现场：follow=1 但底部慢慢往上移）。只有明显离开跟底区才当假跟随。
 */
export const STICK_FALSE_FOLLOW_GAP_PX = 720;

/**
 * 跟底态是否还要写 scrollTop。
 *
 * 已贴底且内容未长高时再赋 scrollTop=scrollHeight，只会制造可见 !JUMP
 * （现场：停手后 follow=1、gap≈1、h±133、src=scrollToBottom 上下互殴）。
 * 骤降帧同样拒写，等测高回涨后再贴。
 */
export function shouldWriteStickToBottom(input: {
  distanceFromBottom: number;
  prevContentHeight: number;
  nextContentHeight: number;
  shrinkSkipPx?: number;
  bottomEpsilonPx?: number;
  falseFollowGapPx?: number;
}): boolean {
  const prev = input.prevContentHeight;
  const next = input.nextContentHeight;
  const shrinkSkip = input.shrinkSkipPx ?? STICK_SHRINK_SKIP_PX;
  const bottomEps = input.bottomEpsilonPx ?? STICK_WRITE_BOTTOM_EPSILON_PX;
  const falseFollowGap = input.falseFollowGapPx ?? STICK_FALSE_FOLLOW_GAP_PX;
  const gap = input.distanceFromBottom;
  if (prev > 0 && next < prev - shrinkSkip) return false;
  if (prev > 0 && gap <= bottomEps && next <= prev) {
    return false;
  }
  // 高度没涨、且已离开跟底区：勿从阅读中部猛吸到底（结束态 dH=0、Δ+2897）。
  // 近底（gap ≤ falseFollow）即使未长高也要追——流式漏帧 / 塌高回涨会死在
  // 「follow=1 但 gap≈200 不吸底」（现场 scroll 19423/20203 · lastTurn 露底外）。
  if (prev > 0 && next <= prev && gap > falseFollowGap) return false;
  const growth = next - prev;
  // 近底流式：允许追上已累积的空隙（单帧 growth 常远小于 gap）。
  // 假跟随：人已在中部/顶部（gap 明显超过一屏），且空隙远大于本次长高，才拒写。
  if (
    prev > 0 &&
    growth > 0 &&
    gap > falseFollowGap &&
    gap > growth + 48
  ) {
    return false;
  }
  // 水位被清零：只拦「人已远离底部」的凭空猛吸；近底/收口贴底仍要写。
  if (prev <= 0 && gap > falseFollowGap) return false;
  return true;
}

/**
 * virtualizer 动态测高后的滚动补偿裁决。
 * 宽度 resize 会让多条消息在相邻帧分批测高；此时逐条补偿 scrollTop 会形成可见抖动。
 */
export function shouldAdjustVirtualizerForItemSizeChange(input: {
  following: boolean;
  suppressAdjustment: boolean;
  contentWidthChanging: boolean;
  itemEnd: number;
  scrollTop: number;
  /** 往下读时上方行因截图测高变高，再补 scrollTop 会像整窗往上抽一下。 */
  userScrollIntent?: TimelineUserScrollIntent;
}): boolean {
  if (input.suppressAdjustment || input.following || input.contentWidthChanging) {
    return false;
  }
  // 用户正在往下划：交给浏览器自然把下方内容推开；勿再抬 scrollTop。
  if (input.userScrollIntent === "towardBottom") {
    return false;
  }
  return input.itemEnd <= input.scrollTop;
}

/** 未观察滚动的判定容差：小于该值的 scrollTop 回退视为亚像素抖动，不算用户上滚。 */
const UNOBSERVED_SCROLL_EPSILON_PX = 2;

export type TimelineUserScrollIntent = "none" | "awayFromBottom" | "towardBottom" | "unknown";

/** wheel 的 deltaY 与 scrollTop 同向：负值阅读更早内容，正值靠近底部。 */
export function timelineWheelScrollIntent(deltaY: number): TimelineUserScrollIntent {
  if (deltaY < 0) return "awayFromBottom";
  if (deltaY > 0) return "towardBottom";
  return "none";
}

/** touch 手指位移与 scrollTop 反向：手指下移表示阅读更早内容。 */
export function timelineTouchScrollIntent(
  previousClientY: number,
  nextClientY: number,
): TimelineUserScrollIntent {
  if (nextClientY > previousClientY) return "awayFromBottom";
  if (nextClientY < previousClientY) return "towardBottom";
  return "none";
}

/** 键盘滚动意图；输入控件内的光标按键不属于 timeline 滚动。 */
export function timelineKeyboardScrollIntent(input: {
  key: string;
  shiftKey: boolean;
  editableTarget: boolean;
}): TimelineUserScrollIntent {
  if (input.editableTarget) return "none";
  if (input.key === "ArrowUp" || input.key === "PageUp" || input.key === "Home") {
    return "awayFromBottom";
  }
  if (input.key === "ArrowDown" || input.key === "PageDown" || input.key === "End") {
    return "towardBottom";
  }
  if (input.key === " ") {
    return input.shiftKey ? "awayFromBottom" : "towardBottom";
  }
  return "none";
}

/**
 * 内容变化 commit 贴底前，对账用户滚动意图。
 *
 * 跟随态由 scroll 事件驱动，但 scroll 事件在滚动发生后的下一渲染帧才派发：
 * 用户上滚（wheel）或测试程序化 scrollTop 赋值之后、事件派发之前，若恰好落进一个
 * totalSize/rowCount 变化的 React commit（流式 delta、ResizeObserver 测高修正、
 * composer 尺寸变化引起的窗口重算），贴底 effect 会拿着**过期的 following=true**
 * 把 scrollTop 拽回底部——用户/测试的上滚被整体吞掉。
 *
 * 对账规则（在贴底动作之前执行，输入为 commit 时刻的实时指标）：
 * 1. 明确向上滚动 → 立即解除跟随，同帧 terminal/layout commit 也必须让位；
 * 2. 没有用户输入 → 原样保持 following，virtualizer/折叠导致的 scrollTop 回退不算上滚；
 * 3. 未观察的上滚回退 → 解除跟随；
 * 4. **绝不**在内容 commit 里把 following false→true：窗裁/测高塌缩会假贴底，
 *    再 scrollToBottom + releaseBalloon 会把中部阅读拽飞（现场 #5428 follow=0→1、
 *    90↔339 抽风）。真滚到底由 `resolveFollowingAfterScroll`（用户 scroll）恢复。
 */
export function reconcileFollowingForContentAnchor(input: {
  /** 当前跟随态（scroll 事件驱动的既有值）。 */
  following: boolean;
  /** commit 时刻（贴底动作前）的实时滚动指标。 */
  metrics: TimelineScrollMetrics;
  /** 组件最近一次「已账目」的 scrollTop（scroll 事件读取值或程序化写入后的回读值）。 */
  lastObservedScrollTop: number;
  /** 当前内容 commit 前捕获到的用户滚动意图；省略时按旧的未知来源对账。 */
  userScrollIntent?: TimelineUserScrollIntent;
  bottomEpsilonPx?: number;
  scrollEpsilonPx?: number;
}): boolean {
  const userScrollIntent = input.userScrollIntent ?? "unknown";
  if (userScrollIntent === "awayFromBottom") return false;
  if (userScrollIntent === "none") return input.following;
  const unobservedUpscroll =
    input.metrics.scrollTop <
    input.lastObservedScrollTop - (input.scrollEpsilonPx ?? UNOBSERVED_SCROLL_EPSILON_PX);
  if (unobservedUpscroll) {
    return false;
  }
  return input.following;
}

/** 「回到底部」按钮可见性：仅在解除跟随且确实存在内容时展示。 */
export function shouldShowBackToBottom(following: boolean, rowCount: number): boolean {
  return !following && rowCount > 0;
}

/** 会话切换 / 首次绑定：重置为跟随（打开会话定位到最新消息）。 */
export function initialFollowing(): boolean {
  return true;
}

// ── loadOlder：prepend 滚动锚定（虚拟滚动前插的经典坑）──
//
// 语义：向窗口顶部前插历史行时，用户正在读的行（锚点）在视口中的位置不得跳动。
// 虚拟列表下前插只改总高度（既有 turn 按 turnId 缓存测量值，不重挂不重测），
// 因此锚定恢复 = scrollTop 平移「前插内容撑高的那段」：
//   scrollTop' = scrollTop + (nextTotalSize - prevTotalSize)
// 前提：既有 render unit key 稳定（getItemKey=turnId）且同一帧内无其它测量修正——
// prepend commit 里新行只有估计高度，后续 ResizeObserver 修正走 virtualizer
// 的常规 shift 逻辑，不再经此函数。

export interface PrependVirtualAnchor {
  key: string;
  /** 锚点 measurement 起点相对视口顶部的偏移。 */
  offsetTop: number;
  start: number;
}

/**
 * 同一稳定 key 在 prepend 后需要施加的 scrollTop 修正量。
 *
 * 触发 loadOlder 到 rows 提交之间，恢复布局或 virtualizer 可能先改写
 * scrollTop；只叠加 measurement.start 的差值会把这段中间位移重复计入。以触发瞬间
 * 保存的视口偏移计算绝对目标，再减实时 scrollTop，才能稳定恢复原阅读位置。
 */
export function prependVirtualAnchorAdjustment(
  previous: PrependVirtualAnchor,
  next: PrependVirtualAnchor,
  currentScrollTop: number,
): number | null {
  if (previous.key !== next.key) return null;
  if (
    !Number.isFinite(previous.offsetTop) ||
    !Number.isFinite(next.start) ||
    !Number.isFinite(currentScrollTop)
  ) {
    return null;
  }
  return next.start - previous.offsetTop - currentScrollTop;
}

interface PrependAnchorInput {
  /** 上一 commit 的窗口首行 rowId（null = 尚无行）。 */
  prevFirstRowId: number | null;
  /** 本 commit 的窗口首行 rowId（null = 行被清空）。 */
  nextFirstRowId: number | null;
  /** 上一 commit 的虚拟列表总高度。 */
  prevTotalSize: number;
  /** 本 commit 的虚拟列表总高度。 */
  nextTotalSize: number;
}

/**
 * 前插后的 scrollTop 平移量。仅当「首行 rowId 变小」（真前插）时返回正平移；
 * 追加/替换/清空/首帧一律 null（不动滚动位置，交给底部锚定逻辑）。
 */
export function prependScrollAdjustment(input: PrependAnchorInput): number | null {
  if (input.prevFirstRowId === null || input.nextFirstRowId === null) {
    return null;
  }
  if (input.nextFirstRowId >= input.prevFirstRowId) return null;
  const delta = input.nextTotalSize - input.prevTotalSize;
  return delta > 0 ? delta : null;
}

/** 顶部触发阈值：距顶小于该距离视为「到顶」，自动拉取更早一窗。 */
const LOAD_OLDER_TRIGGER_PX = 64;

/** 提前两个视口补页，网络与渲染应在用户抵达窗口边界前完成。 */
const LOAD_OLDER_PREFETCH_VIEWPORTS = 2;

export function historyPrefetchTriggerPx(viewportHeight: number): number {
  if (!Number.isFinite(viewportHeight) || viewportHeight <= 0) {
    return LOAD_OLDER_TRIGGER_PX;
  }
  return Math.max(LOAD_OLDER_TRIGGER_PX, viewportHeight * LOAD_OLDER_PREFETCH_VIEWPORTS);
}

/**
 * 目录补拉完成时是否仍允许自动贴底。
 * 请求是异步的：开始时的近底几何已经过期，必须再读持久用户滚动权。
 */
export function shouldStickToBottomAfterDirectoryHydration(input: {
  requested: boolean;
  userAdjustedScroll: boolean;
  following: boolean;
  hasRunningUnit: boolean;
}): boolean {
  return (
    input.requested &&
    !input.userAdjustedScroll &&
    !input.following &&
    !input.hasRunningUnit
  );
}

/**
 * 用户是否在中部/上部读历史（非跟底）。
 * 用**实时几何**，不靠 scroll memory（记忆常滞后 wasPinned=true → 误 pin 贴底）。
 * 现场 2026-12-11：follow=0 上拉时目录 loadAllOlder + force stick / prependAnchorAdjust
 * 互殴 → before 同参连打 + 视口乱跳。
 */
export function isReadingHistoryAwayFromBottom(input: {
  following?: boolean;
  scrollTop: number;
  viewportHeight: number;
  contentHeight: number;
  /** 用户主动离底阅读历史；此状态由「回到底部/真实回底」清除，不能用手势 TTL 代替。 */
  userAdjustedScroll?: boolean;
  /** 距底超过该倍数视口视为读历史；默认 0.35。 */
  minBottomGapViewports?: number;
}): boolean {
  if (input.following === true) return false;
  // 【self-evolution-bot · 2026-12-16 · 第152轮 · 模型:glm-5.4】
  // 用户已上滚后，即使几何顶 scrollTop=0 / 近底 gap 很小，也仍在读历史。
  // 原判据在这两处返回 false，目录 loadAllOlder 会与逐页 loadOlder 重入，
  // 且 hydration 完成后的迟到 force stick 会把用户拽回底部。
  if (input.userAdjustedScroll === true) return true;
  const viewport = Number(input.viewportHeight);
  const top = Number(input.scrollTop);
  const content = Number(input.contentHeight);
  if (!Number.isFinite(viewport) || viewport <= 0) return false;
  if (!Number.isFinite(top) || top <= 8) return false;
  if (!Number.isFinite(content) || content <= 0) return false;
  const gap = Math.max(0, content - viewport - top);
  const minGap = viewport * (input.minBottomGapViewports ?? 0.35);
  return gap >= minGap;
}

/**
 * scroll 事件是否应触发 loadOlder（到顶预取带 + 可拉 + 非在途）。
 *
 * 跟底中禁止预取：软顶后尾窗往往只有一屏多高，max(scrollTop) 永远 ≤ 2×视口，
 * 若不看 following 会 loadOlder↔soft-cap↔scrollToBottom 死循环
 * （发消息后最新消息不显示、上滚又被拽回底、切会话偶发正常再滚又乱）。
 * ZCode 语义：following = 用户要看最新；只有上滚阅读历史才补更早页。
 *
 * 短尾窗近底也禁止预取（即便 follow=false）：内容只有一屏多时整条滚动条都落在
 * 「距顶 ≤ 2×视口」里，刚离底上滚一点就会 loadOlder → prepend 把 scrollTop
 * 猛推一截（滚轮 !JUMP prependAnchorAdjust「蹦高」）。须先离开近底区，或真到顶
 * （scrollTop≤64）才拉。
 *
 * 用户正在往下读（towardBottom）时也禁止「预取带」loadOlder：CUA 长轮截图场景下
 * scrollTop 常落在 2×视口内，往下划会误触发 loadOlder → prependAnchorAdjust
 * 把 scrollTop 猛加一截，肉眼就是「往下划却整窗往上蹦」。真到顶（≤64）仍放行。
 */
export function shouldTriggerLoadOlder(input: {
  scrollTop: number;
  canLoadOlder: boolean;
  loadingOlder: boolean;
  triggerPx?: number;
  /** 跟底中为 true 时绝不预取。省略则保持旧行为（仅几何）。 */
  following?: boolean;
  /** 距底像素；与 viewportHeight 一起用于短尾窗近底门闸。 */
  distanceFromBottom?: number;
  viewportHeight?: number;
  /** 与 capture 层登记的 wheel/touch/keyboard 意图对齐；省略则不额外门闸。 */
  userScrollIntent?: TimelineUserScrollIntent;
}): boolean {
  if (input.following === true) return false;
  if (
    input.userScrollIntent === "towardBottom" &&
    input.scrollTop > LOAD_OLDER_TRIGGER_PX
  ) {
    return false;
  }
  const viewport = Number(input.viewportHeight);
  const gap = Number(input.distanceFromBottom);
  if (
    Number.isFinite(viewport) &&
    viewport > 0 &&
    Number.isFinite(gap) &&
    gap < viewport &&
    input.scrollTop > LOAD_OLDER_TRIGGER_PX
  ) {
    return false;
  }
  return (
    input.canLoadOlder &&
    !input.loadingOlder &&
    input.scrollTop <= (input.triggerPx ?? LOAD_OLDER_TRIGGER_PX)
  );
}
