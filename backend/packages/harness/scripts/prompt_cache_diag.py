#!/usr/bin/env python
"""Prompt-cache 偏低深挖：对照同 thread 相邻 model 调用，抓 role 断裂 / 假 user / 前缀漂移。

用法（在 backend/ 下）：
    python packages/harness/scripts/prompt_cache_diag.py --thread ebf2a80b-258f-…
    python packages/harness/scripts/prompt_cache_diag.py --thread ebf2a80b --seq 175
    python packages/harness/scripts/prompt_cache_diag.py --days 1 --min-pct 75 --top 15

只读观测库。命中率低当 bug 查：先扫样本，再 --thread 对前缀。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evoflow.observability.cache_metrics import (  # noqa: E402
    CACHE_HIT_RATE_SOFT_LOW,
    diagnose_cache_hit,
    inspect_request_cache_risks,
)


def _default_db() -> Path:
    """Resolve obs DB; EVOFLOW_HOME may be ~/.evoflow while desktop writes profiles/default."""
    rel = Path("data") / "observability" / "evoflow_observability.db"
    cands: list[Path] = []
    home = (os.environ.get("EVOFLOW_HOME") or "").strip()
    if home:
        root = Path(home).expanduser()
        cands.append(root / rel)
        cands.append(root / "profiles" / "default" / rel)
    cands.append(Path.home() / ".evoflow" / "profiles" / "default" / rel)
    cands.append(Path.home() / ".evoflow" / rel)
    base = Path.home() / ".evoflow" / "profiles"
    if base.is_dir():
        cands.extend(q / rel for q in sorted(base.iterdir()))
    existing = [p for p in dict.fromkeys(cands) if p.is_file()]
    if not existing:
        return Path.home() / ".evoflow" / "profiles" / "default" / rel
    # Active desktop DB is usually the largest; break ties by mtime.
    return max(existing, key=lambda p: (p.stat().st_size, p.stat().st_mtime))


def _connect(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _hit_pct(read: int, miss: int) -> float | None:
    denom = read + miss
    if denom <= 0:
        return None
    return 100.0 * read / denom


def _overhead(usage_raw: str | None) -> tuple[int | None, int | None]:
    if not usage_raw:
        return None, None
    try:
        u = json.loads(usage_raw)
        oh = (u or {}).get("prompt_overhead") if isinstance(u, dict) else None
        if not isinstance(oh, dict):
            return None, None
        return oh.get("system_tokens"), oh.get("tools_tokens")
    except (json.JSONDecodeError, TypeError, ValueError):
        return None, None


def _vendor_body(request_raw: str | None) -> dict | None:
    if not request_raw:
        return None
    try:
        obj = json.loads(request_raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    # Stored shape may be {messages, tools, …} or wrapped
    if "messages" in obj:
        return obj
    inner = obj.get("request") or obj.get("body") or obj.get("payload")
    return inner if isinstance(inner, dict) else obj


def _tools_fp(body: dict | None) -> str:
    if not body:
        return ""
    tools = body.get("tools")
    try:
        return json.dumps(tools, sort_keys=True, ensure_ascii=False, default=str)[:200]
    except (TypeError, ValueError):
        return str(type(tools))


def _msg_prefix_equal(a: dict | None, b: dict | None, n: int) -> bool | None:
    if not a or not b:
        return None
    ma = a.get("messages") if isinstance(a.get("messages"), list) else []
    mb = b.get("messages") if isinstance(b.get("messages"), list) else []
    if n <= 0:
        return True
    try:
        return json.dumps(ma[:n], sort_keys=True, ensure_ascii=False, default=str) == json.dumps(
            mb[:n], sort_keys=True, ensure_ascii=False, default=str
        )
    except (TypeError, ValueError):
        return None


def scan_low(
    con: sqlite3.Connection,
    *,
    days: float,
    min_pct: float,
    top: int,
    min_seq: int,
) -> None:
    print(f"=== 偏低样本（近 {days} 天，main，命中率<{min_pct:.0f}%，seq≥{min_seq}）===")
    rows = con.execute(
        """
        SELECT id, thread_id, model_call_seq, message_count,
               COALESCE(cache_read_tokens,0) AS r,
               COALESCE(cache_miss_tokens,0) AS m,
               started_at, model, usage_json
        FROM evoflow_obs_model_invocations
        WHERE invocation_kind='main'
          AND started_at >= datetime('now', ?)
          AND (COALESCE(cache_read_tokens,0)+COALESCE(cache_miss_tokens,0)) > 2000
          AND COALESCE(model_call_seq,0) >= ?
        ORDER BY started_at DESC
        LIMIT 500
        """,
        (f"-{days} days", min_seq),
    ).fetchall()
    shown = 0
    for row in rows:
        pct = _hit_pct(int(row["r"]), int(row["m"]))
        if pct is None or pct >= min_pct:
            continue
        sys_t, tools_t = _overhead(row["usage_json"])
        diag = diagnose_cache_hit(
            cache_read_tokens=int(row["r"]),
            cache_miss_tokens=int(row["m"]),
            model_call_seq=row["model_call_seq"],
            message_count=row["message_count"],
            invocation_kind="main",
            system_tokens=sys_t,
            tools_tokens=tools_t,
        )
        print(
            f"  {pct:5.1f}% read={int(row['r']):6d} miss={int(row['m']):6d} "
            f"seq={row['model_call_seq']} msgs={row['message_count']} "
            f"status={diag['status']} thread={str(row['thread_id'] or '')[:36]}"
        )
        for n in (diag.get("notes") or [])[:3]:
            print(f"      · {n}")
        shown += 1
        if shown >= top:
            break
    if not shown:
        print("  （无样本）")
    else:
        print("  → 深挖：python packages/harness/scripts/prompt_cache_diag.py --thread <id> [--seq N]")


def dig_thread(
    con: sqlite3.Connection,
    *,
    thread_substr: str,
    focus_seq: int | None,
) -> None:
    rows = con.execute(
        """
        SELECT id, model_call_seq, message_count,
               COALESCE(cache_read_tokens,0) AS r,
               COALESCE(cache_miss_tokens,0) AS m,
               started_at, model, usage_json, request_json
        FROM evoflow_obs_model_invocations
        WHERE thread_id LIKE ? AND invocation_kind='main'
        ORDER BY model_call_seq ASC
        """,
        (f"%{thread_substr}%",),
    ).fetchall()
    if not rows:
        print(f"未找到 thread LIKE %{thread_substr}%")
        return

    print(f"=== thread 深挖（{len(rows)} main calls，匹配 {thread_substr!r}）===\n")
    print(f"{'seq':>5} {'pct':>6} {'read':>7} {'miss':>7} {'msgs':>5}  notes")
    prev_row = None
    focus_row = None
    for row in rows:
        pct = _hit_pct(int(row["r"]), int(row["m"]))
        sys_t, tools_t = _overhead(row["usage_json"])
        body = _vendor_body(row["request_json"])
        risks = inspect_request_cache_risks(
            body,
            system_tokens=sys_t,
            tools_tokens=tools_t,
            cache_read_tokens=int(row["r"]),
        )
        pct_s = f"{pct:.1f}%" if pct is not None else "—"
        flag = ""
        if pct is not None and pct < CACHE_HIT_RATE_SOFT_LOW * 100 and int(row["model_call_seq"] or 0) >= 3:
            flag = " !"
        short = (risks[0][:48] + "…") if risks else ""
        print(
            f"{int(row['model_call_seq'] or 0):5d} {pct_s:>6} {int(row['r']):7d} "
            f"{int(row['m']):7d} {str(row['message_count'] or '—'):>5}{flag}  {short}"
        )
        if focus_seq is not None and int(row["model_call_seq"] or 0) == focus_seq:
            focus_row = row
            # compare to previous
            if prev_row is not None:
                print("\n--- 与上一调用对照 ---")
                prev_body_local = _vendor_body(prev_row["request_json"])
                n_prev = len((prev_body_local or {}).get("messages") or [])
                eq = _msg_prefix_equal(prev_body_local, body, n_prev)
                print(f"  prev seq={prev_row['model_call_seq']} msgs={prev_row['message_count']}")
                print(f"  messages 前缀(相对 prev 全长 {n_prev}) 相等: {eq}")
                print(
                    f"  tools 序列化同: "
                    f"{_tools_fp(prev_body_local) == _tools_fp(body)}"
                )
                ps, pt = _overhead(prev_row["usage_json"])
                print(f"  prev overhead system={ps} tools={pt}  curr system={sys_t} tools={tools_t}")
                print(f"  prev cache_read={prev_row['r']} → curr={row['r']}")
            print("\n--- 本调用结构风险 ---")
            diag = diagnose_cache_hit(
                cache_read_tokens=int(row["r"]),
                cache_miss_tokens=int(row["m"]),
                model_call_seq=row["model_call_seq"],
                message_count=row["message_count"],
                invocation_kind="main",
                system_tokens=sys_t,
                tools_tokens=tools_t,
                request_json=body,
            )
            for n in diag.get("notes") or []:
                print(f"  · {n}")
            msgs = (body or {}).get("messages") if body else None
            if isinstance(msgs, list) and msgs:
                print("\n--- 末尾 role 带 ---")
                for i, m in enumerate(msgs[-8:]):
                    idx = len(msgs) - 8 + i
                    if not isinstance(m, dict):
                        continue
                    role = str(m.get("role") or "")
                    text = str(m.get("content") if isinstance(m.get("content"), str) else m.get("content") or "")
                    preview = " ".join(text.split())[:90]
                    mark = ""
                    if idx > 0 and isinstance(msgs[idx - 1], dict):
                        if role == "user" and str(msgs[idx - 1].get("role")) == "tool":
                            mark = "  *** tool→user ***"
                    print(f"  [{idx}] {role:10} n={len(text):5}{mark} | {preview}")
        prev_row = row

    if focus_seq is not None and focus_row is None:
        print(f"\n未找到 seq={focus_seq}")


def main(argv: list[str] | None = None) -> int:
    # Windows gbK console: avoid UnicodeEncodeError on arrows / marks in notes
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Prompt-cache 偏低诊断（只读观测库）")
    ap.add_argument("--db", default="", help="观测库路径")
    ap.add_argument("--thread", default="", help="thread_id 子串，深挖该对话")
    ap.add_argument("--seq", type=int, default=None, help="深挖时对照的 model_call_seq")
    ap.add_argument("--days", type=float, default=2.0)
    ap.add_argument("--min-pct", type=float, default=75.0, help="扫描阈值（低于此命中率）")
    ap.add_argument("--min-seq", type=int, default=3, help="扫描时忽略冷启动前几轮")
    ap.add_argument("--top", type=int, default=12)
    args = ap.parse_args(argv)

    db = Path(args.db) if args.db else _default_db()
    if not db.is_file():
        print(f"观测库不存在: {db}", file=sys.stderr)
        return 2
    print(f"# {db}\n")
    con = _connect(db)
    try:
        if args.thread.strip():
            dig_thread(con, thread_substr=args.thread.strip(), focus_seq=args.seq)
        else:
            scan_low(
                con,
                days=args.days,
                min_pct=args.min_pct,
                top=args.top,
                min_seq=args.min_seq,
            )
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
