/**
 * snapshot 抬 turnNavigatorDirectoryRevision 的闸门：
 * online 尾窗刷新不得抬（防 ROWS_RANGE_REPEAT）；订投影/新问/rewind 必须抬。
 *
 * 运行：npx vitest run tests/turn-navigator-directory-invalidate.test.ts
 */
import { describe, expect, it } from "vitest";
import { shouldInvalidateTurnNavigatorDirectoryOnSnapshot } from "../src/zcode-ui/v4/conversationProjectionStore.ts";
import type { ConversationSnapshot } from "@zcode/shared/zcode-protocol-v4";

function row(
  rowId: number,
  kind: "userInput" | "assistantText" | "turnHeader",
  origin?: "realUser",
): Record<string, unknown> {
  if (kind === "userInput") {
    return {
      rowId,
      turnId: `t-${rowId}`,
      entityId: `e-${rowId}`,
      kind,
      origin: origin ?? "realUser",
      text: `q${rowId}`,
      state: "completedSuccess",
    };
  }
  return {
    rowId,
    turnId: `t-${rowId}`,
    entityId: `e-${rowId}`,
    kind,
    text: `a${rowId}`,
    state: "completedSuccess",
  };
}

function snap(
  windowRows: Record<string, unknown>[],
  opts?: { logEpoch?: string; firstRowId?: number; totalCount?: number },
): ConversationSnapshot {
  const ids = windowRows.map((r) => Number(r.rowId));
  return {
    sessionId: "sess",
    logEpoch: opts?.logEpoch ?? "epoch-1",
    seq: 1,
    rows: {
      window: windowRows as never,
      firstRowId: opts?.firstRowId ?? Math.min(...ids),
      totalCount: opts?.totalCount ?? Math.max(...ids),
    },
    control: { canStop: false, phase: "completedSuccess" },
    backgroundWorks: [],
    subagents: { running: [] },
  } as ConversationSnapshot;
}

describe("shouldInvalidateTurnNavigatorDirectoryOnSnapshot", () => {
  it("订投影首帧 / recovery → 抬", () => {
    const next = snap([row(1, "userInput"), row(2, "assistantText")]);
    expect(
      shouldInvalidateTurnNavigatorDirectoryOnSnapshot({
        previous: null,
        next,
        subscribeMode: "snapshot",
        recovery: false,
        hadAppliedBase: false,
      }),
    ).toBe(true);
    expect(
      shouldInvalidateTurnNavigatorDirectoryOnSnapshot({
        previous: next,
        next,
        subscribeMode: null,
        recovery: true,
        hadAppliedBase: true,
      }),
    ).toBe(true);
  });

  it("同 epoch online 尾窗裁短（软顶）→ 不抬", () => {
    const full = snap(
      [
        row(1, "userInput"),
        row(2, "assistantText"),
        row(60, "userInput"),
        row(61, "assistantText"),
        row(62, "userInput"),
        row(81, "assistantText"),
      ],
      { firstRowId: 1, totalCount: 81 },
    );
    const tail = snap(
      [row(62, "userInput"), row(81, "assistantText")],
      { firstRowId: 1, totalCount: 81 },
    );
    expect(
      shouldInvalidateTurnNavigatorDirectoryOnSnapshot({
        previous: full,
        next: tail,
        subscribeMode: null,
        recovery: false,
        hadAppliedBase: true,
      }),
    ).toBe(false);
  });

  it("online 出现新的 realUser 问 → 抬", () => {
    const prev = snap([row(1, "userInput"), row(2, "assistantText")]);
    const next = snap([
      row(1, "userInput"),
      row(2, "assistantText"),
      row(10, "userInput"),
      row(11, "assistantText"),
    ]);
    expect(
      shouldInvalidateTurnNavigatorDirectoryOnSnapshot({
        previous: prev,
        next,
        subscribeMode: null,
        recovery: false,
        hadAppliedBase: true,
      }),
    ).toBe(true);
  });

  it("epoch 变化 → 抬", () => {
    const prev = snap([row(1, "userInput")], { logEpoch: "a" });
    const next = snap([row(1, "userInput")], { logEpoch: "b" });
    expect(
      shouldInvalidateTurnNavigatorDirectoryOnSnapshot({
        previous: prev,
        next,
        subscribeMode: null,
        recovery: false,
        hadAppliedBase: true,
      }),
    ).toBe(true);
  });
});
