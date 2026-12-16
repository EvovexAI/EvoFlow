/**
 * 2026-11-22 对齐 ZCode 全窗：releaseBalloon 退役为 no-op，不得裁掉上滚前插历史。
 * 旧闩逻辑（裁窗后再禁 autoBackfill）已删除——全窗持有即稳定滚动条。
 */
import { describe, expect, it, vi } from "vitest";
import { ConversationProjectionStore } from "../src/zcode-ui/v4/conversationProjectionStore.ts";
import type { ConversationTransport } from "../src/zcode-ui/v4/transport.ts";
import type { ConversationRow } from "../src/zcode-shared/zcode-protocol-v4/index.ts";

function makeRow(
  rowId: number,
  kind: ConversationRow["kind"],
  turnId: string,
  extra: Record<string, unknown> = {},
): ConversationRow {
  return { rowId, turnId, kind, ...extra } as ConversationRow;
}

function balloonWindow(n: number): ConversationRow[] {
  const rows: ConversationRow[] = [];
  for (let i = 1; i <= n; i += 1) {
    const turnId = `t-${Math.floor((i - 1) / 20)}`;
    if ((i - 1) % 20 === 0) {
      rows.push(makeRow(i, "turnHeader", turnId, { state: "completedSuccess" }));
    } else if ((i - 1) % 20 === 1) {
      rows.push(makeRow(i, "userInput", turnId, { origin: "realUser", text: `q${i}` }));
    } else {
      rows.push(makeRow(i, "toolCall", turnId, { status: "success", toolCallId: `tc-${i}` }));
    }
  }
  return rows;
}

function mockTransport(olderPages: ConversationRow[][]): ConversationTransport {
  let page = 0;
  return {
    onAssemblyFault: () => () => {},
    onRuntimeRestart: () => () => {},
    subscribe: vi.fn(async () => ({ subscriptionId: "sub-test" })),
    unsubscribe: vi.fn(async () => {}),
    command: vi.fn(async () => ({})),
    rowsRange: vi.fn(async () => {
      const rows = olderPages[page] ?? [];
      page += 1;
      return {
        rows,
        hasMore: page < olderPages.length,
        atLogEpoch: "1",
      };
    }),
  } as unknown as ConversationTransport;
}

describe("full-window projection (ZCode align)", () => {
  it("releaseBalloon is a no-op and does not shrink the window", async () => {
    const window = balloonWindow(500);
    const store = new ConversationProjectionStore(
      "conversation/tip-latch-test",
      mockTransport([
        balloonWindow(200).map((r) => ({ ...r, rowId: r.rowId - 200 })),
      ]),
    );
    (store as unknown as { setState: (p: object) => void }).setState({
      status: "ready",
      snapshot: {
        sessionId: "tip-latch-test",
        logEpoch: "1",
        seq: 1,
        revision: 1,
        phase: "idle",
        title: "",
        control: { canStop: false, phase: "idle" },
        rows: {
          firstRowId: 1,
          lastRowId: 500,
          totalCount: 2000,
          window,
        },
      },
      loadingOlder: false,
    });

    const released = store.releaseBalloonForFollowingTip();
    expect(released).toBe(false);
    expect(store.getState().snapshot!.rows.window.length).toBe(500);

    await store.close();
  });
});

describe("clipGhostRowsBeyondTip / optimistic settle", () => {
  it("clips FE tip rows above hub tip", async () => {
    const window: ConversationRow[] = [];
    for (let i = 1770; i <= 1791; i += 1) {
      // tip 之上必须是空壳幽灵才允许裁；有正文的行由下一用例保护。
      window.push(
        makeRow(i, "assistantText", i <= 1778 ? "live" : "ghost", {
          text: i <= 1778 ? `r${i}` : "",
          entityId: i <= 1778 ? undefined : `empty-run-cleared-${i}`,
          state: i <= 1778 ? "complete" : "interrupted",
        }),
      );
    }
    const store = new ConversationProjectionStore(
      "conversation/tip-ghost",
      mockTransport([[]]),
    );
    (store as unknown as { setState: (p: object) => void }).setState({
      status: "live",
      snapshot: {
        sessionId: "tip-ghost",
        logEpoch: "1",
        seq: 10,
        revision: 1,
        rows: {
          firstRowId: 1,
          totalCount: 1791,
          window,
        },
      },
      optimisticCommands: [],
    });

    expect(store.clipGhostRowsBeyondTip(1778)).toBe(true);
    const tip =
      store.getState().snapshot!.rows.window[
        store.getState().snapshot!.rows.window.length - 1
      ]!.rowId;
    expect(tip).toBe(1778);
    expect(store.getState().snapshot!.rows.window.some((r) => r.rowId > 1778)).toBe(false);
    await store.close();
  });

  it("refuses to clip real assistant text beyond stale hub tip (!EMPTY_ASSISTANT)", async () => {
    const store = new ConversationProjectionStore(
      "conversation/tip-ghost-real",
      mockTransport([[]]),
    );
    (store as unknown as { setState: (p: object) => void }).setState({
      status: "live",
      snapshot: {
        sessionId: "tip-ghost-real",
        logEpoch: "1",
        seq: 10,
        revision: 1,
        rows: {
          firstRowId: 231,
          totalCount: 234,
          window: [
            makeRow(231, "turnHeader", "run-07e4dc", { state: "completedSuccess" }),
            makeRow(232, "userInput", "run-07e4dc", {
              origin: "realUser",
              text: "啥意思 你在干嘛",
            }),
            makeRow(233, "reasoning", "run-07e4dc", {
              state: "complete",
              text: "简短说明",
            }),
            makeRow(234, "assistantText", "run-07e4dc", {
              state: "complete",
              text: "刚才那段写得太绕，是我的问题。",
            }),
          ],
        },
      },
      optimisticCommands: [],
    });

    // 过期 catchup 缓存 hubTip=232，但 tip 上已有真回复——禁止裁。
    expect(store.clipGhostRowsBeyondTip(232)).toBe(false);
    const tip =
      store.getState().snapshot!.rows.window[
        store.getState().snapshot!.rows.window.length - 1
      ]!.rowId;
    expect(tip).toBe(234);
    expect(
      store
        .getState()
        .snapshot!.rows.window.some(
          (r) => r.kind === "assistantText" && String((r as { text?: string }).text || "").includes("太绕"),
        ),
    ).toBe(true);
    await store.close();
  });

  it("settles optimistic sendText when mirror userInput text matches (no sourceCommandId)", async () => {
    const issuedAt = 1_000_000;
    const store = new ConversationProjectionStore(
      "conversation/opt-text",
      mockTransport([[]]),
    );
    (store as unknown as { setState: (p: object) => void }).setState({
      status: "live",
      snapshot: {
        sessionId: "opt-text",
        logEpoch: "1",
        seq: 1,
        revision: 1,
        pendingCommands: [],
        queue: { items: [] },
        rows: {
          firstRowId: 1,
          totalCount: 2,
          window: [
            makeRow(1, "userInput", "run-a", {
              origin: "realUser",
              text: "补票助手在哪儿啊？",
              createdAt: issuedAt + 50,
            }),
            makeRow(2, "assistantText", "run-a", { text: "我先查一下" }),
          ],
        },
      },
      optimisticCommands: [
        {
          commandId: "cmd-1",
          type: "sendText",
          issuedAt,
          text: "补票助手在哪儿啊？",
        },
      ],
    });

    (store as unknown as { reconcileOptimistic: (s: unknown) => void }).reconcileOptimistic(
      store.getState().snapshot,
    );
    expect(store.getState().optimisticCommands).toHaveLength(0);
    await store.close();
  });
});
