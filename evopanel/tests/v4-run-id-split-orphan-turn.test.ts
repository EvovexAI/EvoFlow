import { describe, expect, it } from "vitest";
import { buildConversationTurnRenderUnits } from "../src/zcode-ui/v4/conversationTurnRenderUnits.ts";
import type { ConversationRow } from "@zcode/shared/zcode-protocol-v4";

/**
 * 直播中 AG-UI turnId（run-*）与 DB remint turnId（uuid）双轨 → 多出「工作中 1 秒」。
 */
describe("run_id split orphan turn", () => {
  it("hides no-user empty running orphan while user turn is live", () => {
    const rows: ConversationRow[] = [
      {
        rowId: 1,
        turnId: "run-45a7a956",
        kind: "turnHeader",
        origin: "userInput",
        state: "running",
        startedAt: 1_000,
        createdAt: 1_000,
        createdAtSeq: 1,
      },
      {
        rowId: 2,
        turnId: "run-45a7a956",
        kind: "userInput",
        text: "你说干嘛啊",
        origin: "realUser",
        createdAt: 1_001,
        createdAtSeq: 2,
        actions: { canEdit: false },
      },
      {
        rowId: 3,
        turnId: "run-45a7a956",
        kind: "assistantText",
        state: "complete",
        text: "我是资讯专员，稍等。",
        createdAt: 1_002,
        createdAtSeq: 3,
      },
      {
        rowId: 4,
        turnId: "run-45a7a956",
        kind: "toolCall",
        toolCallId: "tc-1",
        toolName: "web_search",
        status: "running",
        inputText: '{"query":"AI"}',
        createdAt: 1_003,
        createdAtSeq: 4,
      },
      // DB remint 孤儿：无用户，空壳 assistantText → 「工作中 1 秒」
      {
        rowId: 10,
        turnId: "91346318-6354-4f0a-b111-aaaaaaaaaaaa",
        kind: "turnHeader",
        origin: "userInput",
        state: "running",
        startedAt: 1_050,
        createdAt: 1_050,
        createdAtSeq: 10,
      },
      {
        rowId: 11,
        turnId: "91346318-6354-4f0a-b111-aaaaaaaaaaaa",
        kind: "assistantText",
        state: "streaming",
        text: "",
        createdAt: 1_051,
        createdAtSeq: 11,
      },
    ];

    const units = buildConversationTurnRenderUnits(rows, {
      sessionBusy: true,
      nowMs: 2_000,
    });
    expect(units).toHaveLength(1);
    expect(units[0]?.turnId).toBe("run-45a7a956");
    expect(units[0]?.visibleUserInputs[0]?.text).toBe("你说干嘛啊");
  });

  it("keeps a single uuid turn after remint (no sibling run-* live)", () => {
    const rows: ConversationRow[] = [
      {
        rowId: 1,
        turnId: "91346318-6354-4f0a-b111-aaaaaaaaaaaa",
        kind: "turnHeader",
        origin: "userInput",
        state: "completedSuccess",
        startedAt: 1_000,
        endedAt: 5_000,
        createdAt: 1_000,
        createdAtSeq: 1,
      },
      {
        rowId: 2,
        turnId: "91346318-6354-4f0a-b111-aaaaaaaaaaaa",
        kind: "userInput",
        text: "你说干嘛啊",
        origin: "realUser",
        createdAt: 1_001,
        createdAtSeq: 2,
        actions: { canEdit: false },
      },
      {
        rowId: 3,
        turnId: "91346318-6354-4f0a-b111-aaaaaaaaaaaa",
        kind: "assistantText",
        state: "complete",
        text: "简报如下…",
        createdAt: 1_002,
        createdAtSeq: 3,
      },
    ];
    const units = buildConversationTurnRenderUnits(rows, {
      sessionBusy: false,
      nowMs: 6_000,
    });
    expect(units).toHaveLength(1);
    expect(units[0]?.turnId).toBe("91346318-6354-4f0a-b111-aaaaaaaaaaaa");
  });
});
