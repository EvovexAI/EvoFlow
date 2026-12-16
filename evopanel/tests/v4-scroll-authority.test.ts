import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import {
  countTimeGuardSites,
  decideScrollWrite,
  type ScrollAuthoritySnapshot,
} from "../src/zcode-ui/v4/scrollAuthority.js";
import {
  shouldStickToBottomAfterDirectoryHydration,
} from "../src/zcode-ui/v4/timelineScrollAnchor.js";

const base = (patch: Partial<ScrollAuthoritySnapshot> = {}): ScrollAuthoritySnapshot => ({
  epoch: 3,
  userAway: false,
  ...patch,
});

describe("V4 scroll authority (pure arbiter)", () => {
  it("stale epoch is rejected before any other rule is consulted", () => {
    // 现场（2026-12-16 轨迹）：切会话后，旧会话的异步回调带着旧几何回来写新视口。
    // 旧回调连「用户是否上滚」都不该再读——读的是旧会话的状态。
    expect(
      decideScrollWrite(base({ epoch: 4, userAway: true }), {
        intent: "follow-stream",
        epoch: 3,
      }),
    ).toEqual({ allowed: false, reason: "stale-epoch" });
    // 同代际 + 未离底 → 放行（规则不能把正常跟底一起拦掉）。
    expect(
      decideScrollWrite(base(), { intent: "follow-stream", epoch: 3 }),
    ).toEqual({ allowed: true });
  });

  it("user latch blocks unsolicited repositioning but keeps back-to-bottom working", () => {
    // 现场（轨迹 #461~#470）：请求开局在近底记 requested=true，网络返回前用户已上滚；
    // wheel TTL 过期后旧回调仍把人拽回底部。
    const state = base({ userAway: true });
    expect(decideScrollWrite(state, { intent: "follow-stream", epoch: 3 })).toEqual({
      allowed: false,
      reason: "user-owns",
    });
    // 「回到底部」按钮必须永远有效，否则点了没反应。
    expect(
      decideScrollWrite(state, { intent: "back-to-bottom", epoch: 3 }),
    ).toEqual({ allowed: true });
  });

  it("epoch is checked even for back-to-bottom (a stale session may not scroll the new one)", () => {
    expect(
      decideScrollWrite(base({ epoch: 9 }), { intent: "back-to-bottom", epoch: 3 }),
    ).toEqual({ allowed: false, reason: "stale-epoch" });
  });

  // 【self-evolution-bot · 2026-12-16 · 第153轮 · 模型:glm-5.4】下面两条是反证用例：
  // 第152轮把 prepend 平移排除在仲裁器外，本轮把它接进来时最容易犯的错就是顺手让它
  // 被「用户闩」拦掉——那等于用户上滚读历史触发 loadOlder 后，阅读位置被新行顶走。
  // 先证「没拦错」，再谈「拦对了」。
  it("prepend compensation is allowed while the user is reading history", () => {
    const state = base({ userAway: true });
    expect(decideScrollWrite(state, { intent: "prepend-anchor", epoch: 3 })).toEqual({
      allowed: true,
    });
  });

  it("restore is allowed while the user is reading history, but a stale restore is rejected", () => {
    // restore 恢复的是用户离开前所在的位置，不是程序替用户做的决定 → 用户闩不拦。
    expect(decideScrollWrite(base({ userAway: true }), { intent: "restore", epoch: 3 })).toEqual({
      allowed: true,
    });
    // 但代际必须校验：切走后旧会话的 rAF 恢复回调不得把新会话拽到旧位置。
    expect(decideScrollWrite(base({ epoch: 9 }), { intent: "restore", epoch: 3 })).toEqual({
      allowed: false,
      reason: "stale-epoch",
    });
  });

  it("directory hydration completion re-reads live scroll authority", () => {
    const request = {
      requested: true,
      following: false,
      hasRunningUnit: false,
    };
    expect(
      shouldStickToBottomAfterDirectoryHydration({
        ...request,
        userAdjustedScroll: true,
      }),
    ).toBe(false);
    expect(
      shouldStickToBottomAfterDirectoryHydration({
        ...request,
        userAdjustedScroll: false,
      }),
    ).toBe(true);
  });

  it("does not add new TTL time guards to the timeline", () => {
    // 门禁：时间闸是竞态补丁不是修复。基线 3 个 UntilRef / 6 处 now() 算术，
    // 新增即等于又加了一个「X 毫秒内别动」的猜测。
    const source = readFileSync(
      join(__dirname, "../src/zcode-ui/v4/ConversationTimeline.tsx"),
      "utf8",
    );
    const counts = countTimeGuardSites(source);
    expect(counts.untilRefDeclarations).toBeLessThanOrEqual(3);
    expect(counts.nowArithmeticSites).toBeLessThanOrEqual(6);
  });
});
