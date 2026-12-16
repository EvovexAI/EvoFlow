import { describe, expect, it } from "vitest";
import {
  anchorActionAfterContentChange,
  isReadingHistoryAwayFromBottom,
  reconcileFollowingForContentAnchor,
  resolveFollowingAfterScroll,
  shouldTriggerLoadOlder,
  shouldStickToBottomAfterDirectoryHydration,
  shouldWriteStickToBottom,
  timelineWheelScrollIntent,
} from "../src/zcode-ui/v4/timelineScrollAnchor.js";
import { TimelineRowHeightCache } from "../src/zcode-ui/v4/timelineRowHeightCache.js";
import {
  classifyScrollTopVerdict,
  formatScrollTopVerdict,
} from "../src/react/v4/v4-viewport-scroll-tap.js";

describe("V4 timeline scroll anchor (history upscroll)", () => {
  it("live geometry detects mid-history reading (blocks directory pin / loadAllOlder)", () => {
    // 现场：follow=0 上拉中部时目录 before 连打 + prependAnchorAdjust/force stick 乱跳。
    expect(
      isReadingHistoryAwayFromBottom({
        following: false,
        scrollTop: 1500,
        viewportHeight: 613,
        contentHeight: 3837,
      }),
    ).toBe(true);
    expect(
      isReadingHistoryAwayFromBottom({
        following: true,
        scrollTop: 1500,
        viewportHeight: 613,
        contentHeight: 3837,
      }),
    ).toBe(false);
    // 贴底几何（scrollTop≈max）：允许目录补拉 / 事后贴底
    expect(
      isReadingHistoryAwayFromBottom({
        following: false,
        scrollTop: 3224,
        viewportHeight: 613,
        contentHeight: 3837,
      }),
    ).toBe(false);
  });

  it("explicit away-from-bottom remains history at the exact top and near bottom", () => {
    // 2026-12-16 现场：结束态 follow=0，上滚到 top=0 后 loadOlder；
    // 663→317 的窗回缩又让目录补拉重入，完成回调在 wheel TTL 到期后抢回贴底权。
    for (const metrics of [
      { scrollTop: 0, viewportHeight: 613, contentHeight: 5163 },
      { scrollTop: 64, viewportHeight: 613, contentHeight: 935 },
      { scrollTop: 2278, viewportHeight: 613, contentHeight: 5982 },
    ]) {
      expect(
        isReadingHistoryAwayFromBottom({
          following: false,
          userAdjustedScroll: true,
          ...metrics,
        }),
      ).toBe(true);
    }
    // 只有真实回底/回底按钮释放闩后才恢复目录补拉；不能按时间自动过期。
    expect(
      isReadingHistoryAwayFromBottom({
        following: true,
        userAdjustedScroll: false,
        scrollTop: 322,
        viewportHeight: 613,
        contentHeight: 935,
      }),
    ).toBe(false);
  });

  it("late directory result must not reclaim bottom after the user scrolls away", () => {
    // 请求开局在近底时记录 requested=true；网络返回前用户已上滚，
    // 即使 wheel TTL 已过期，也不能用旧几何 force scrollToBottom。
    const base = {
      requested: true,
      following: false,
      hasRunningUnit: false,
    };
    expect(
      shouldStickToBottomAfterDirectoryHydration({
        ...base,
        userAdjustedScroll: true,
      }),
    ).toBe(false);
    expect(
      shouldStickToBottomAfterDirectoryHydration({
        ...base,
        userAdjustedScroll: false,
      }),
    ).toBe(true);
    expect(
      shouldStickToBottomAfterDirectoryHydration({
        ...base,
        following: true,
        userAdjustedScroll: false,
      }),
    ).toBe(false);
    expect(
      shouldStickToBottomAfterDirectoryHydration({
        ...base,
        hasRunningUnit: true,
        userAdjustedScroll: false,
      }),
    ).toBe(false);
  });

  it("following blocks loadOlder even when scrollTop sits in prefetch band (short soft-cap tail)", () => {
    // 现场：已显示~80/全量2000+，max scrollTop≈300 ≤ 2×视口，跟底中若仍预取
    // → loadOlder↔soft-cap↔scrollToBottom 死循环，发消息后最新不显示。
    expect(
      shouldTriggerLoadOlder({
        scrollTop: 302,
        canLoadOlder: true,
        loadingOlder: false,
        triggerPx: 1230,
        following: true,
      }),
    ).toBe(false);
    // 已离开近底（gap≥视口）才允许预取
    expect(
      shouldTriggerLoadOlder({
        scrollTop: 302,
        canLoadOlder: true,
        loadingOlder: false,
        triggerPx: 1230,
        following: false,
        distanceFromBottom: 800,
        viewportHeight: 600,
      }),
    ).toBe(true);
  });

  it("short tail near-bottom does not prefetch (prevents prepend JUMP bounce)", () => {
    // 现场：66/122 近底 gap≈0、follow=false、scrollTop 仍≤2×视口 → 一上滚就
    // loadOlder → prependAnchorAdjust !JUMP「蹦高」。
    expect(
      shouldTriggerLoadOlder({
        scrollTop: 389,
        canLoadOlder: true,
        loadingOlder: false,
        triggerPx: 1230,
        following: false,
        distanceFromBottom: 0,
        viewportHeight: 600,
      }),
    ).toBe(false);
    // 真到顶（scrollTop≤64）即使近底几何也允许拉
    expect(
      shouldTriggerLoadOlder({
        scrollTop: 40,
        canLoadOlder: true,
        loadingOlder: false,
        triggerPx: 1230,
        following: false,
        distanceFromBottom: 0,
        viewportHeight: 600,
      }),
    ).toBe(true);
  });

  it("content commit must not reclaim follow on false at-bottom (collapse→scrollToBottom steal)", () => {
    // 现场 #5428：follow=0 中部阅读时窗/测高塌缩 → 假贴底 → reconcile 把 follow
    // 抢回 true → scrollToBottom + releaseBalloon 90↔339 → 预取雪崩。
    const collapsedNearBottom = {
      scrollTop: 0,
      viewportHeight: 615,
      contentHeight: 900,
    };
    expect(
      reconcileFollowingForContentAnchor({
        following: false,
        metrics: collapsedNearBottom,
        lastObservedScrollTop: 4327,
        userScrollIntent: "towardBottom",
      }),
    ).toBe(false);
    expect(
      reconcileFollowingForContentAnchor({
        following: false,
        metrics: collapsedNearBottom,
        lastObservedScrollTop: 4327,
        userScrollIntent: "unknown",
      }),
    ).toBe(false);
    // 已在跟底时保持跟底（不误伤流式贴底）
    expect(
      reconcileFollowingForContentAnchor({
        following: true,
        metrics: collapsedNearBottom,
        lastObservedScrollTop: 0,
        userScrollIntent: "towardBottom",
      }),
    ).toBe(true);
  });

  it("towardBottom blocks prefetch band (CUA screenshot scroll-down JUMP)", () => {
    // 现场：电脑控制长轮截图 · follow=0 · scrollTop 落在 2×视口内往下划，
    // 误 loadOlder → prependAnchorAdjust Δ+1892，肉眼「往下划却整窗往上蹦」。
    expect(
      shouldTriggerLoadOlder({
        scrollTop: 338,
        canLoadOlder: true,
        loadingOlder: false,
        triggerPx: 1230,
        following: false,
        distanceFromBottom: 3552,
        viewportHeight: 615,
        userScrollIntent: "towardBottom",
      }),
    ).toBe(false);
    // 同上几何，上滚意图仍允许预取
    expect(
      shouldTriggerLoadOlder({
        scrollTop: 338,
        canLoadOlder: true,
        loadingOlder: false,
        triggerPx: 1230,
        following: false,
        distanceFromBottom: 3552,
        viewportHeight: 615,
        userScrollIntent: "awayFromBottom",
      }),
    ).toBe(true);
    // 真到顶（≤64）即使正在往下划也放行（刚离开顶边）
    expect(
      shouldTriggerLoadOlder({
        scrollTop: 40,
        canLoadOlder: true,
        loadingOlder: false,
        triggerPx: 1230,
        following: false,
        distanceFromBottom: 5000,
        viewportHeight: 615,
        userScrollIntent: "towardBottom",
      }),
    ).toBe(true);
  });

  it("idle near-bottom must not rewrite scrollTop on height shrink/noop (h±133 thrash)", () => {
    // 现场 #3632–#3640：停手 follow=1 gap≈1，内容 h-133 仍 scrollToBottom → !JUMP 上移；
    // 回涨后再贴 → 下跳；与 soft-cap/测高微抖叠成「已经停了还在抽」。
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 1,
        prevContentHeight: 2846,
        nextContentHeight: 2713,
      }),
    ).toBe(false);
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 1,
        prevContentHeight: 2846,
        nextContentHeight: 2846,
      }),
    ).toBe(false);
    // 真长高（新气泡/流式）即使曾贴底也要写
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 133,
        prevContentHeight: 2713,
        nextContentHeight: 2846,
      }),
    ).toBe(true);
    // 大骤降（半屏白风险）无论是否贴底都拒写
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 200,
        prevContentHeight: 3000,
        nextContentHeight: 2400,
      }),
    ).toBe(false);
    // 结束态截图/换窗：高度没涨但人在中部，禁止 scrollToBottom 拽底（dH=0 Δ+2897）。
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 1800,
        prevContentHeight: 5300,
        nextContentHeight: 5300,
      }),
    ).toBe(false);
    // 流式近底积 gap、本帧高度未涨：仍要追（follow=1 gap≈200 不吸底）。
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 205,
        prevContentHeight: 20623,
        nextContentHeight: 20623,
      }),
    ).toBe(true);
    // 人被钳到顶部后内容回涨：离底远超一屏且远大于长高，禁止再吸底。
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 4200,
        prevContentHeight: 2000,
        nextContentHeight: 5900,
      }),
    ).toBe(false);
    // 真贴底后截图把整页撑高：空隙约等于长高，仍要跟。
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 900,
        prevContentHeight: 4000,
        nextContentHeight: 4900,
      }),
    ).toBe(true);
    // 流式漏几帧：gap 已累积到一两百、单帧只长高几十，必须允许追上（否则越漂越远）。
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 180,
        prevContentHeight: 4000,
        nextContentHeight: 4030,
      }),
    ).toBe(true);
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 520,
        prevContentHeight: 4100,
        nextContentHeight: 4140,
      }),
    ).toBe(true);
    // 水位被清零且人已远离底部：不要凭空猛吸。
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 2500,
        prevContentHeight: 0,
        nextContentHeight: 5300,
      }),
    ).toBe(false);
    // 水位清零但近底：收口/首贴仍要写。
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 80,
        prevContentHeight: 0,
        nextContentHeight: 5300,
      }),
    ).toBe(true);
    // 用户点「回到底部」/切会话跟底不得走这道拒写（ConversationTimeline
    // scrollToBottom({ force:true })）；否则 follow=1 停在 top=0 空白。
  });

  it("stuck-at-top while following needs force stick (selectSession blank)", () => {
    // 复现：水位清零 + scrollTop=0 + 内容已高 → 普通 shouldWrite 拒写；
    // ConversationTimeline 对 follow 卡顶必须 force（本测只锁裁决语义）。
    expect(
      shouldWriteStickToBottom({
        distanceFromBottom: 10005,
        prevContentHeight: 0,
        nextContentHeight: 10618,
      }),
    ).toBe(false);
  });

  it("wheel awayFromBottom must release following even when content looks short", () => {
    // 估高偏矮时 scrollHeight≈clientHeight，「看似」不足一屏；上滚意图仍必须解除跟随。
    expect(timelineWheelScrollIntent(-40)).toBe("awayFromBottom");
    expect(
      reconcileFollowingForContentAnchor({
        following: true,
        metrics: { scrollTop: 0, viewportHeight: 615, contentHeight: 576 },
        lastObservedScrollTop: 0,
        userScrollIntent: "awayFromBottom",
      }),
    ).toBe(false);
    expect(anchorActionAfterContentChange(false)).toBe("hold");
  });

  it("awayFromBottom scroll event must not re-pin following when height collapse clamps near bottom", () => {
    // 结束态上滚：未测高 turn 换入 → scrollHeight 塌缩 → 浏览器钳到贴底几何。
    // 若仍按 isAtBottom 恢复跟随，随后测高 stickToBottom 会把人拽回底部。
    const nearBottom = { scrollTop: 520, viewportHeight: 600, contentHeight: 1150 };
    expect(
      resolveFollowingAfterScroll({
        following: false,
        source: "user",
        userScrollIntent: "awayFromBottom",
        metrics: nearBottom,
      }),
    ).toBe(false);
    // 意图已过期的「假贴底」也不得自动恢复跟随。
    expect(
      resolveFollowingAfterScroll({
        following: false,
        source: "user",
        userScrollIntent: "none",
        metrics: nearBottom,
      }),
    ).toBe(false);
    // 用户明确向下滚回底部时才恢复。
    expect(
      resolveFollowingAfterScroll({
        following: false,
        source: "user",
        userScrollIntent: "towardBottom",
        metrics: nearBottom,
      }),
    ).toBe(true);
  });

  it("cleared height cache falls back to estimate (reasoning layout epoch change)", () => {
    const cache = new TimelineRowHeightCache();
    cache.set("turn-a", 120);
    expect(cache.estimate("turn-a", 72)).toBe(120);
    cache.clear();
    expect(cache.estimate("turn-a", 72)).toBe(72);
  });

  it("overlay top verdict distinguishes no-older vs can-autoload vs loading", () => {
    expect(
      classifyScrollTopVerdict({
        scrollTop: 0,
        clientHeight: 600,
        scrollHeight: 4000,
        hasOlder: false,
        loadingOlder: false,
        firstRowId: 1,
        windowFirstRowId: 1,
      }),
    ).toBe("geom_top_no_older");
    expect(
      classifyScrollTopVerdict({
        scrollTop: 0,
        clientHeight: 600,
        scrollHeight: 4000,
        hasOlder: true,
        loadingOlder: false,
        firstRowId: 1,
        windowFirstRowId: 200,
      }),
    ).toBe("geom_top_can_autoload");
    expect(
      classifyScrollTopVerdict({
        scrollTop: 0,
        clientHeight: 600,
        scrollHeight: 4000,
        hasOlder: true,
        loadingOlder: true,
        firstRowId: 1,
        windowFirstRowId: 200,
      }),
    ).toBe("geom_top_loading");
    expect(formatScrollTopVerdict("geom_top_no_older")).toContain("无更早");
  });
});
