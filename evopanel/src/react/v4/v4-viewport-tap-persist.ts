/**
 * 视口调试浮层：把 stream / api / scroll / timing 抽头落到会话目录，
 * 避免内存环被挤掉后「数据抖动消失」。
 *
 * 桌面端：`~/.evoflow/logs/stream-compare/{sessionId}/overlay/viewport-*.log`
 * 浏览器：localStorage 环（同会话最近 N 条），浮层启动时可回灌。
 */

export type ViewportTapPersistKind =
  | "stream"
  | "api"
  | "scroll"
  | "timing"
  | "page"
  | "anomaly";

const LS_PREFIX = "EVOFLOW_V4_VIEWPORT_TAP:";
const LS_MAX_PER_KIND = 120;
const MAX_LINE_CHARS = 48_000;

type PersistLine = {
  atMs: number;
  kind: ViewportTapPersistKind;
  payload: unknown;
};

import { sanitizeSessionLogId } from "../lib/stream-compare-file-log.js";

/** 与 stream-compare 主日志同一把 sanitize（非法字符归 '_' 而不是直接删）——
 * 之前这套独立实现把 ':'/'.' 直接删掉，同一会话在 stream-compare 下炸出两个目录
 * （`proactive_self-evolution-bot_chat_…` 与 `proactiveself-evolution-botchat…` 双份落盘）。
 * probe-* 合成会话返回空串，调用方直接跳过。 */
function sanitizeSessionId(raw: string): string {
  const trimmed = String(raw || "").trim();
  if (/^probe-/i.test(trimmed)) return "";
  return sanitizeSessionLogId(trimmed);
}

function lsKey(sessionId: string, kind: ViewportTapPersistKind): string {
  return `${LS_PREFIX}${sessionId}:${kind}`;
}

function hasTauriInvoke(): boolean {
  try {
    return Boolean(
      (window as Window & { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__,
    );
  } catch {
    return false;
  }
}

function channelFor(kind: ViewportTapPersistKind): string {
  switch (kind) {
    case "stream":
      return "viewport-stream";
    case "api":
      return "viewport-api";
    case "scroll":
      return "viewport-scroll";
    case "timing":
      return "viewport-timing";
    case "page":
      return "viewport-page";
    case "anomaly":
      return "viewport-anomaly";
  }
}

/** 清掉视口 tap 占的 LS，避免撑爆配额导致员工会话键写不进去。 */
export function purgeViewportTapLocalStorage(): number {
  let removed = 0;
  try {
    const doomed: string[] = [];
    for (let i = localStorage.length - 1; i >= 0; i -= 1) {
      const k = localStorage.key(i);
      if (k && k.startsWith(LS_PREFIX)) doomed.push(k);
    }
    for (const k of doomed) {
      localStorage.removeItem(k);
      removed += 1;
    }
  } catch {
    /* ignore */
  }
  return removed;
}

function appendLocalStorage(
  sessionId: string,
  kind: ViewportTapPersistKind,
  line: PersistLine,
): void {
  // 桌面端已有 stream-compare 文件；再灌 LS 曾把配额顶满（~10MB），
  // 导致 evopanel_last_* / focused_employee 静默写失败 → 刷新钉错员工。
  if (hasTauriInvoke()) return;
  try {
    const key = lsKey(sessionId, kind);
    const prevRaw = localStorage.getItem(key);
    const prev: PersistLine[] = prevRaw ? (JSON.parse(prevRaw) as PersistLine[]) : [];
    const next = Array.isArray(prev) ? prev.slice(-(LS_MAX_PER_KIND - 1)) : [];
    next.push(line);
    localStorage.setItem(key, JSON.stringify(next));
  } catch {
    try {
      purgeViewportTapLocalStorage();
    } catch {
      /* ignore */
    }
  }
}

function appendTauri(
  sessionId: string,
  kind: ViewportTapPersistKind,
  message: string,
): void {
  if (!hasTauriInvoke()) return;
  try {
    void import("@tauri-apps/api/core").then((m) =>
      m.invoke("append_stream_compare_log", {
        channel: channelFor(kind),
        sessionKey: sessionId,
        runId: "overlay",
        message: message.slice(0, MAX_LINE_CHARS),
      }),
    );
  } catch {
    /* best-effort */
  }
}

/** 同步写内存侧 LS + 异步写桌面会话目录。sessionId 空则跳过。 */
export function persistViewportTap(
  sessionId: string | null | undefined,
  kind: ViewportTapPersistKind,
  payload: unknown,
): void {
  const sid = sanitizeSessionId(String(sessionId || ""));
  if (!sid) return;
  const atMs = Date.now();
  const line: PersistLine = { atMs, kind, payload };
  appendLocalStorage(sid, kind, line);
  let text = "";
  try {
    text = JSON.stringify(payload);
  } catch {
    text = String(payload);
  }
  if (!text) return;
  appendTauri(sid, kind, text);
}

/** 从 localStorage 回灌（桌面文件不回读，避免启动 IO）。 */
export function loadPersistedViewportTaps<T = unknown>(
  sessionId: string | null | undefined,
  kind: ViewportTapPersistKind,
  limit = LS_MAX_PER_KIND,
): T[] {
  const sid = sanitizeSessionId(String(sessionId || ""));
  if (!sid) return [];
  try {
    const raw = localStorage.getItem(lsKey(sid, kind));
    if (!raw) return [];
    const arr = JSON.parse(raw) as PersistLine[];
    if (!Array.isArray(arr)) return [];
    return arr
      .slice(-Math.max(1, limit))
      .map((row) => row?.payload as T)
      .filter((p) => p != null);
  } catch {
    return [];
  }
}
