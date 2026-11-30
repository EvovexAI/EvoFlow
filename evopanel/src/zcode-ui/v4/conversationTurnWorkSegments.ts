import type {
  AssistantTextRow,
  ConversationRow,
  TurnHeaderRow,
  UserInputRow,
} from "@zcode/shared/zcode-protocol-v4";
import {
  ENABLE_CUA_TOOL_CALL_GROUPING,
  prepareCuaGroupFlowItems,
} from "@/v4/conversationCuaGroups.js";
import { buildConversationFlowItems } from "@/v4/conversationTurnFlowItems.js";
import type { AssistantWorkRow, ConversationTurnFlowItem } from "@/v4/conversationTurnFlowItems.js";

export interface ConversationTurnWorkStatus {
  state: "running" | "completed" | "interrupted";
  durationMs?: number;
}

export interface ConversationTurnWorkSegment {
  key: string;
  triggerRow?: UserInputRow;
  flowItems: ConversationTurnFlowItem[];
  assistantWorkRows: AssistantWorkRow[];
  assistantHistoryRows: AssistantWorkRow[];
  assistantFollowingRows: AssistantWorkRow[];
  assistantHistoryDefaultOpen: boolean;
  workStatus?: ConversationTurnWorkStatus;
}

export function resolveConversationTurnWorkStatus(
  header: TurnHeaderRow | undefined,
  workRows: readonly AssistantWorkRow[],
  isRunning: boolean,
  durationMs: number | undefined,
  isInterrupted = false,
): ConversationTurnWorkStatus | undefined {
  if (header?.executionKind === "controlOnly") return undefined;
  const hasWork =
    isRunning ||
    workRows.length > 0 ||
    (header?.executionKind === "agent" ? durationMs !== undefined : (durationMs ?? 0) > 0);
  if (!hasWork) return undefined;
  return {
    state: isRunning ? "running" : isInterrupted ? "interrupted" : "completed",
    ...(durationMs !== undefined ? { durationMs } : {}),
  };
}

export function resolveConversationTurnWorkDurationMs(
  header: TurnHeaderRow | undefined,
  options: { nowMs?: number; fallbackStartedAt?: number },
  isRunning: boolean,
): number | undefined {
  // 运行中优先吃 UI 时钟；缺 turnHeader 时用 userInput 锚点，避免裸「工作中」无秒数。
  // 仅当 header 仍为 running（或尚无 header）时才信 startedAt——已 sealed 的头若被误标
  // running，旧 startedAt 会让「已工作」接着上一轮继续走。
  if (isRunning && options.nowMs !== undefined) {
    const headerRunning = !header || header.state === "running";
    const startedAt = headerRunning
      ? (header?.startedAt ?? options.fallbackStartedAt)
      : options.fallbackStartedAt !== undefined &&
          header.endedAt !== undefined &&
          options.fallbackStartedAt > header.endedAt
        ? options.fallbackStartedAt
        : options.nowMs;
    if (startedAt !== undefined) {
      return Math.max(options.nowMs - startedAt, 0);
    }
    return 0;
  }
  if (!header) return undefined;
  if (header.activeMs !== undefined) return header.activeMs;
  if (header.endedAt !== undefined) return Math.max(header.endedAt - header.startedAt, 0);
  return undefined;
}

interface DraftVisualWorkSegment {
  orderedRows: ConversationRow[];
  triggerRow?: UserInputRow;
}

function isUserInputRow(row: ConversationRow): row is UserInputRow {
  return row.kind === "userInput";
}

function isAssistantTextRow(row: ConversationRow): row is AssistantTextRow {
  return row.kind === "assistantText";
}

function isAssistantWorkRow(row: ConversationRow): row is AssistantWorkRow {
  return row.kind !== "turnHeader" && row.kind !== "userInput";
}

/**
 * 终态：把「可见正文之后」的非正文 row（思考/终端等）抽到正文前。
 *
 * soft catchup / remint 偶发把工具行排到结论后面，侧栏就会出现
 * 「已处理 → 最终答复 → 思考/终端」的错乱顺序。运行中保留 following，避免长轮闪动。
 */
function reorderSettledStrayWorkBeforeVisibleText(options: {
  orderedRows: readonly ConversationRow[];
  visibleAssistantTextRow?: AssistantTextRow;
  pullRowIds: ReadonlySet<number>;
}): ConversationRow[] {
  const visibleId = options.visibleAssistantTextRow?.rowId;
  if (visibleId == null || options.pullRowIds.size === 0) {
    return [...options.orderedRows];
  }
  const head: ConversationRow[] = [];
  const pulled: ConversationRow[] = [];
  const rest: ConversationRow[] = [];
  let pastVisible = false;
  for (const row of options.orderedRows) {
    if (isAssistantTextRow(row) && row.rowId === visibleId) {
      pastVisible = true;
      rest.push(row);
      continue;
    }
    if (!pastVisible) {
      head.push(row);
      continue;
    }
    if (isAssistantWorkRow(row) && options.pullRowIds.has(row.rowId)) {
      pulled.push(row);
      continue;
    }
    rest.push(row);
  }
  return [...head, ...pulled, ...rest];
}

function splitVisualWorkSegments(rows: readonly ConversationRow[]): DraftVisualWorkSegment[] {
  const segments: DraftVisualWorkSegment[] = [];
  let current: DraftVisualWorkSegment = { orderedRows: [] };
  for (const row of rows) {
    if (isUserInputRow(row) && row.guided === true && current.orderedRows.length > 0) {
      segments.push(current);
      current = { orderedRows: [], triggerRow: row };
    }
    current.orderedRows.push(row);
  }
  if (current.orderedRows.length > 0) segments.push(current);
  return segments;
}

function resolveSegmentDurationMs(options: {
  header?: TurnHeaderRow;
  segmentIndex: number;
  triggerRow?: UserInputRow;
  nextTriggerRow?: UserInputRow;
  segmentRunning: boolean;
  segmentCount: number;
  nowMs?: number;
  fallbackStartedAt?: number;
}): number | undefined {
  const fact =
    (options.triggerRow?.entityId
      ? options.header?.workSegments?.find(
          (candidate) => candidate.triggerEntityId === options.triggerRow?.entityId,
        )
      : undefined) ?? options.header?.workSegments?.[options.segmentIndex];
  if (options.segmentRunning && options.nowMs !== undefined) {
    const headerRunning = !options.header || options.header.state === "running";
    // 运行中优先本段 trigger / header；已 sealed 的头不用旧 fact.startedAt，
    // 否则下一轮发送后「已工作」会从上一轮的起点接着走。
    const startedAt = headerRunning
      ? (fact?.startedAt ??
        options.triggerRow?.createdAt ??
        options.header?.startedAt ??
        options.fallbackStartedAt)
      : options.triggerRow?.createdAt ??
        (options.fallbackStartedAt !== undefined &&
        options.header?.endedAt !== undefined &&
        options.fallbackStartedAt > options.header.endedAt
          ? options.fallbackStartedAt
          : options.nowMs);
    if (startedAt !== undefined) {
      return Math.max(0, options.nowMs - startedAt);
    }
    return 0;
  }
  if (fact?.activeMs !== undefined) return fact.activeMs;
  if (fact?.endedAt !== undefined) return Math.max(0, fact.endedAt - fact.startedAt);
  if (options.segmentCount === 1) {
    return resolveConversationTurnWorkDurationMs(
      options.header,
      { nowMs: options.nowMs, fallbackStartedAt: options.fallbackStartedAt },
      false,
    );
  }
  // 兼容旧 guide snapshot：新 CLI 会下发 workSegments；仅旧数据缺事实时才按
  // guided row 的稳定时间边界恢复，避免刷新后又退回整个 turn 的单一工时。
  const startedAt = options.triggerRow?.createdAt ?? options.header?.startedAt;
  const endedAt = options.nextTriggerRow?.createdAt ?? options.header?.endedAt;
  if (startedAt !== undefined && endedAt !== undefined) return Math.max(0, endedAt - startedAt);
  return undefined;
}

export function buildConversationTurnWorkSegments(options: {
  key: string;
  header?: TurnHeaderRow;
  orderedRows: readonly ConversationRow[];
  assistantTailRows: readonly AssistantWorkRow[];
  latestAssistantTextRow?: AssistantTextRow;
  isRunning: boolean;
  isLastTurn: boolean;
  isInterrupted: boolean;
  forceOpenHistory: boolean;
  timelineOnly: boolean;
  nowMs?: number;
  fallbackStartedAt?: number;
}): ConversationTurnWorkSegment[] {
  const visualDrafts = splitVisualWorkSegments(options.orderedRows);
  const tailRowIds = new Set(options.assistantTailRows.map((row) => row.rowId));
  return visualDrafts.map((segment, segmentIndex) => {
    const segmentAssistantRows = segment.orderedRows.filter(isAssistantWorkRow);
    const segmentTailRows = segmentAssistantRows.filter((row) => tailRowIds.has(row.rowId));
    const segmentFlowRows = segmentAssistantRows.filter((row) => !tailRowIds.has(row.rowId));
    const segmentRunning = segmentIndex === visualDrafts.length - 1 && options.isRunning;
    // ZCode 语义：每个 visual segment 只把「当前段末正文」留在折叠外；
    // 更早的 complete 正文进「已工作」历史。以前用 turn 级 latest（canFork 锚点）
    // 或 running 全量 interleave，会把中间答复+usage 永久摊在外面，看起来像
    // 多段「已工作」叠罗汉。
    const segmentTextRows = segmentFlowRows.filter(isAssistantTextRow);
    const lastSegmentText = segmentTextRows.at(-1);
    const streamingSegmentText = [...segmentTextRows]
      .reverse()
      .find((row) => row.state === "streaming");
    // 折叠外正文：结束态只留段末；运行中跟当前流式（没有流式则段末）。
    // 运行中若强行要求「流式==段末」，长工具轮里先流出的 complete 会被提前
    // 折进 history，配合 stick-to-bottom 看起来像「回复闪一下没了」。
    const visibleAssistantTextRow = options.timelineOnly
      ? undefined
      : segmentRunning
        ? (streamingSegmentText ?? lastSegmentText)
        : lastSegmentText;
    const visibleAssistantIndex = visibleAssistantTextRow
      ? segmentFlowRows.findIndex((row) => row.rowId === visibleAssistantTextRow.rowId)
      : -1;
    let segmentHistoryRows = options.timelineOnly
      ? []
      : visibleAssistantIndex < 0
        ? segmentFlowRows
        : segmentFlowRows.slice(0, visibleAssistantIndex);
    let segmentFollowingRows =
      visibleAssistantIndex < 0 ? [] : segmentFlowRows.slice(visibleAssistantIndex + 1);
    // 终态：正文后的思考/工具收进 history，避免侧栏「结论在上、终端在下」
    if (!segmentRunning && !options.timelineOnly && segmentFollowingRows.length > 0) {
      const strayAfter = segmentFollowingRows.filter((row) => !isAssistantTextRow(row));
      if (strayAfter.length > 0) {
        segmentHistoryRows = [...segmentHistoryRows, ...strayAfter];
        segmentFollowingRows = segmentFollowingRows.filter(isAssistantTextRow);
      }
    }
    const orderedRowsForFlow =
      !segmentRunning && !options.timelineOnly && visibleAssistantTextRow
        ? reorderSettledStrayWorkBeforeVisibleText({
            orderedRows: segment.orderedRows,
            visibleAssistantTextRow,
            pullRowIds: new Set(
              segmentHistoryRows
                .filter((row) => !isAssistantTextRow(row))
                .map((row) => row.rowId),
            ),
          })
        : segment.orderedRows;
    const segmentUserStartedAt = segment.orderedRows.find(isUserInputRow)?.createdAt;
    const segmentDurationMs = resolveSegmentDurationMs({
      header: options.header,
      segmentIndex,
      triggerRow: segment.triggerRow,
      nextTriggerRow: visualDrafts[segmentIndex + 1]?.triggerRow,
      segmentRunning,
      segmentCount: visualDrafts.length,
      nowMs: options.nowMs,
      fallbackStartedAt: segmentUserStartedAt ?? options.fallbackStartedAt,
    });
    const segmentWorkStatus = resolveConversationTurnWorkStatus(
      options.header,
      segmentFlowRows,
      segmentRunning,
      segmentDurationMs,
      options.isInterrupted && segmentIndex === visualDrafts.length - 1,
    );
    const segmentKey =
      segmentIndex === 0
        ? options.key
        : `${options.key}:guide:${segment.triggerRow?.entityId ?? segment.triggerRow?.rowId ?? segmentIndex}`;
    const flowItems = buildConversationFlowItems({
      orderedRows: orderedRowsForFlow,
      assistantHistoryRows: segmentHistoryRows,
      assistantFollowingRows: segmentFollowingRows,
      assistantTailRows: segmentTailRows,
      ...(visibleAssistantTextRow ? { visibleAssistantTextRow } : {}),
      ...(options.latestAssistantTextRow
        ? { latestAssistantTextRow: options.latestAssistantTextRow }
        : {}),
      timelineOnly: options.timelineOnly,
    });
    return {
      key: segmentKey,
      ...(segment.triggerRow ? { triggerRow: segment.triggerRow } : {}),
      flowItems: prepareCuaGroupFlowItems(flowItems, {
        enabled: ENABLE_CUA_TOOL_CALL_GROUPING,
        stageTailIsRunning: segmentRunning,
      }),
      assistantWorkRows: segmentAssistantRows,
      assistantHistoryRows: segmentHistoryRows,
      assistantFollowingRows: segmentFollowingRows,
      assistantHistoryDefaultOpen:
        !options.timelineOnly &&
        (options.forceOpenHistory ||
          (options.isLastTurn && segmentWorkStatus?.state === "running") ||
          (visualDrafts.length === 1 &&
            visibleAssistantTextRow === undefined &&
            segmentFlowRows.length > 0)),
      ...(segmentWorkStatus ? { workStatus: segmentWorkStatus } : {}),
    };
  });
}
