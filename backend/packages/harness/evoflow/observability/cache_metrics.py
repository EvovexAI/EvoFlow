"""Prompt-cache rollup and estimated savings for observability dashboards."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from evoflow.observability.cache_pricing import (
    detect_platform,
    estimate_row_cache_savings_cny,
    estimate_row_request_cost_cny,
    pricing_platform_label,
    resolve_cache_price,
    savings_cny_per_mtok,
)
from evoflow.observability.queries import ObservabilityTable, cache_tokens_from_usage_payload


def compute_cache_hit_rate(
    cache_read_tokens: int,
    cache_miss_tokens: int,
    cache_creation_tokens: int = 0,
) -> float | None:
    """Share of prompt-cache-eligible tokens served from cache (0–1).

    - ``None``：供应商未回报任何缓存字段（无法判断）
    - ``0.0``：有未命中/写入但无命中（真·零命中，便于排查偏低）
    """
    read = max(0, int(cache_read_tokens or 0))
    miss = max(0, int(cache_miss_tokens or 0))
    create = max(0, int(cache_creation_tokens or 0))
    denom = read + miss
    if denom <= 0:
        denom = read + create
    if denom <= 0:
        return None
    return round(min(1.0, read / denom), 4)


# 偏低阈值：低于此比例标成 low（运维观测列表/详情可着色）
CACHE_HIT_RATE_LOW = 0.30

# soft-low：已过冷启动但仍明显偏低（用于 thread 深挖 / skill）
CACHE_HIT_RATE_SOFT_LOW = 0.75

# 夹在工具环里的假 user（打穿消息体缓存）
_FAKE_USER_LOOP_MARKERS = (
    "[探索过久]",
    "[探索过久·已拦截]",
    "[重复探索]",
    "[重复调用·已拦截]",
    "[LOOP DETECTED]",
    "[重复失败·已拦截]",
)
# 摘要类 Human：会重建前缀，但不算协议 bug
_SUMMARY_USER_MARKERS = (
    "[CONTEXT COMPACTION",
    "[上下文摘要",
    "[深度压缩摘要",
    "Here is a summary of the conversation to date",
    "Here's a summary of the conversation to date",
)
_VOLATILE_SYSTEM_MARKERS = (
    "<affect>",
    "<context_usage>",
    "<user_profile>",
    "<standing_memory>",
)


def _msg_role(msg: dict[str, Any]) -> str:
    return str(msg.get("role") or msg.get("type") or "").strip().lower()


def _msg_text(msg: dict[str, Any]) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict) and str(p.get("type") or "") == "text":
                parts.append(str(p.get("text") or ""))
        return "".join(parts)
    return str(content or "")


def inspect_request_cache_risks(
    request_payload: dict[str, Any] | str | None,
    *,
    system_tokens: int | None = None,
    tools_tokens: int | None = None,
    cache_read_tokens: int | None = None,
) -> list[str]:
    """从落库 request_json 抓「会打碎前缀缓存」的结构问题。

    不替代供应商侧 TTL/块对齐；专门抓我们自己注入/协议错误。
    """
    notes: list[str] = []
    payload: dict[str, Any] | None = None
    if isinstance(request_payload, str):
        try:
            parsed = json.loads(request_payload)
            payload = parsed if isinstance(parsed, dict) else None
        except (json.JSONDecodeError, TypeError, ValueError):
            payload = None
    elif isinstance(request_payload, dict):
        payload = request_payload

    messages = payload.get("messages") if payload else None
    if not isinstance(messages, list):
        messages = []

    # tool → user：假 user 夹在工具环里 → 消息体前缀常整段 miss（只剩 system+tools）
    protocol_breaks = 0
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        if _msg_role(msg) != "user" or i <= 0:
            continue
        prev = messages[i - 1]
        if isinstance(prev, dict) and _msg_role(prev) == "tool":
            protocol_breaks += 1
            text = _msg_text(msg).strip()
            preview = " ".join(text.split())[:80]
            notes.append(
                f"role 协议断裂：messages[{i}] user 紧跟 tool"
                + (f"（{preview}）" if preview else "")
            )
    if protocol_breaks:
        notes.append(
            f"共 {protocol_breaks} 处 tool→user：供应商常只命中 system+tools，对话史整段 miss"
        )

    # 运行时注入标记（假 user / 摘要 user / 挥发性 system）
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        text = _msg_text(msg).strip()
        role = _msg_role(msg)
        if role == "user":
            for marker in _FAKE_USER_LOOP_MARKERS:
                if text.startswith(marker):
                    notes.append(f"假 user 注入：以 {marker} 开头（应挂 tool 结果，勿做人消息）")
                    break
            else:
                for marker in _SUMMARY_USER_MARKERS:
                    if text.startswith(marker) or text.lower().startswith(marker.lower()):
                        notes.append(
                            f"摘要 user（{marker[:24]}…）：前缀会重建，后续 seq 应回升；勿与 tool→user 混淆"
                        )
                        break
        elif role in {"system", "developer"}:
            for marker in _VOLATILE_SYSTEM_MARKERS:
                if marker in text[:200]:
                    notes.append(f"挥发性 system 段含 {marker}（数字一变即打穿前缀缓存）")
                    break

    # mid-conversation system（除首条外）
    mid_system = sum(
        1
        for i, msg in enumerate(messages)
        if i > 0 and isinstance(msg, dict) and _msg_role(msg) == "system"
    )
    if mid_system:
        notes.append(f"对话中段另有 {mid_system} 条 system：易导致前缀相对上轮漂移")

    # cache_read ≈ system+tools → 消息体未吃到缓存
    read = int(cache_read_tokens or 0)
    sys_t = int(system_tokens or 0)
    tools_t = int(tools_tokens or 0)
    base = sys_t + tools_t
    if read > 0 and base > 0 and abs(read - base) <= 400:
        notes.append(
            f"cache_read({read})≈system+tools({base})：静态前缀命中、消息历史未命中"
        )

    return notes


def diagnose_cache_hit(
    *,
    cache_read_tokens: int | None = None,
    cache_miss_tokens: int | None = None,
    cache_creation_tokens: int | None = None,
    model_call_seq: int | None = None,
    message_count: int | None = None,
    invocation_kind: str | None = None,
    prompt_tokens: int | None = None,
    system_tokens: int | None = None,
    tools_tokens: int | None = None,
    request_json: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
    """单次模型调用的缓存命中诊断（给人看的短句，便于异常排查）。

    返回字段：
    - ``hit_rate`` / ``hit_rate_pct``
    - ``status``: unknown | none | write | low | soft_low | ok
    - ``notes``: 中文原因列表（为何低 / 是什么情况）
    """
    read = max(0, int(cache_read_tokens or 0))
    miss = max(0, int(cache_miss_tokens or 0))
    create = max(0, int(cache_creation_tokens or 0))
    hit_rate = compute_cache_hit_rate(read, miss, create)
    notes: list[str] = []
    kind = str(invocation_kind or "").strip().lower() or "main"
    seq = int(model_call_seq) if model_call_seq is not None else None
    msgs = int(message_count) if message_count is not None else None
    prompt = int(prompt_tokens) if prompt_tokens is not None else None

    if hit_rate is None:
        status = "unknown"
        notes.append("供应商未回报 cache_read/miss（无法计算命中率）")
        if kind not in {"main", ""}:
            notes.append(f"调用类型 {kind}：部分辅助调用本身不走长前缀缓存")
    elif read <= 0 and create > 0 and miss <= 0:
        status = "write"
        notes.append("本轮在写入 prompt cache（creation>0），尚未读到命中")
        if seq == 1:
            notes.append("本 run 第 1 次模型调用：前缀缓存通常从本轮开始建立")
    elif hit_rate <= 0:
        status = "none"
        notes.append("命中 0：有未命中 token，但无 cache_read")
        if seq == 1:
            notes.append("本 run 第 1 次调用：冷启动常见，看同 run 后续 seq 是否回升")
        if create > 0:
            notes.append("同时有 cache_creation：前缀在变或首次落盘")
        if msgs is not None and msgs >= 40:
            notes.append(f"消息条数 {msgs} 偏多：工具结果/长上下文插在可缓存前缀后会打碎命中")
        if prompt is not None and prompt >= 50_000:
            notes.append(f"输入约 {prompt // 1000}k tokens：前缀变动成本高，优先稳住 system/工具 schema")
    elif hit_rate < CACHE_HIT_RATE_LOW:
        status = "low"
        notes.append(
            f"命中率 {hit_rate * 100:.1f}% 偏低（<{CACHE_HIT_RATE_LOW * 100:.0f}%）："
            f"命中 {read} / 未命中 {miss}"
        )
        if create > 0:
            notes.append("有 cache_creation：提示词或工具列表可能相对上轮有变")
        if msgs is not None and msgs >= 30:
            notes.append(f"消息条数 {msgs}：检查是否每轮把大段工具输出塞进前缀附近")
        if seq is not None and seq >= 2 and read < miss:
            notes.append("同 run 已非首轮仍未命中占主导：更像前缀不稳定，而非冷启动")
    elif hit_rate < CACHE_HIT_RATE_SOFT_LOW and seq is not None and seq >= 3:
        status = "soft_low"
        notes.append(
            f"命中率 {hit_rate * 100:.1f}% 偏软（<{CACHE_HIT_RATE_SOFT_LOW * 100:.0f}% 且 seq≥3）："
            f"命中 {read} / 未命中 {miss} — 值得对照上轮 request 前缀"
        )
    else:
        status = "ok"
        notes.append(f"命中率 {hit_rate * 100:.1f}%（命中 {read} / 未命中 {miss}）")

    # 结构风险（有 request / overhead 时追加；ok 时也附上，便于「明明不低但结构脏」）
    risk_notes = inspect_request_cache_risks(
        request_json,
        system_tokens=system_tokens,
        tools_tokens=tools_tokens,
        cache_read_tokens=read,
    )
    for n in risk_notes:
        if n not in notes:
            notes.append(n)
            if status == "ok" and ("协议断裂" in n or "假 user" in n or "system+tools" in n):
                status = "soft_low"

    return {
        "hit_rate": hit_rate,
        "hit_rate_pct": round(hit_rate * 100, 1) if hit_rate is not None else None,
        "status": status,
        "notes": notes,
        "cache_read_tokens": read,
        "cache_miss_tokens": miss,
        "cache_creation_tokens": create,
        "risk_notes": risk_notes,
    }


def _row_cache_triplet(
    *,
    cache_read: int | None,
    cache_create: int | None,
    cache_miss: int | None,
    usage_json: Any,
) -> tuple[int, int, int]:
    read = max(0, int(cache_read or 0))
    create = max(0, int(cache_create or 0))
    miss = max(0, int(cache_miss or 0))
    if read or create or miss:
        return read, create, miss
    if not usage_json:
        return 0, 0, 0
    try:
        u = json.loads(usage_json) if isinstance(usage_json, str) else usage_json
        cache = cache_tokens_from_usage_payload(u)
    except (json.JSONDecodeError, TypeError, ValueError):
        return 0, 0, 0
    return (
        int(cache.get("cache_read_tokens") or 0),
        int(cache.get("cache_creation_tokens") or 0),
        int(cache.get("cache_miss_tokens") or 0),
    )


def cache_triplet_from_row(
    *,
    cache_read: int | None,
    cache_create: int | None,
    cache_miss: int | None,
    usage_json: Any,
) -> tuple[int, int, int]:
    return _row_cache_triplet(
        cache_read=cache_read,
        cache_create=cache_create,
        cache_miss=cache_miss,
        usage_json=usage_json,
    )


def enrich_model_row_cost(row: dict[str, Any]) -> None:
    """Attach ``estimated_cost_cny`` for observability list/detail rows."""
    prompt = int(row.get("usage_input_tokens") or row.get("prompt_tokens") or 0)
    completion = int(row.get("usage_output_tokens") or row.get("completion_tokens") or 0)
    read = int(row.get("usage_cache_read_tokens") or row.get("cache_read_tokens") or 0)
    miss = int(row.get("usage_cache_miss_tokens") or row.get("cache_miss_tokens") or 0)
    create = int(row.get("usage_cache_creation_tokens") or row.get("cache_creation_tokens") or 0)

    if prompt <= 0 and completion <= 0:
        raw = row.get("usage_json")
        if raw:
            try:
                from evoflow.observability.queries import (
                    cache_tokens_from_usage_payload,
                    token_triplet_from_usage_payload,
                )

                u = json.loads(raw) if isinstance(raw, str) else raw
                inp, out_t, _tot = token_triplet_from_usage_payload(u)
                prompt = int(inp or 0)
                completion = int(out_t or 0)
                cache = cache_tokens_from_usage_payload(u)
                if not read:
                    read = int(cache.get("cache_read_tokens") or 0)
                if not miss:
                    miss = int(cache.get("cache_miss_tokens") or 0)
                if not create:
                    create = int(cache.get("cache_creation_tokens") or 0)
            except (json.JSONDecodeError, TypeError, ValueError):
                pass

    if prompt <= 0 and completion <= 0:
        row["estimated_cost_cny"] = None
        return

    cost = estimate_row_request_cost_cny(
        prompt,
        completion,
        cache_read_tokens=read,
        cache_miss_tokens=miss,
        cache_creation_tokens=create,
        provider=str(row.get("provider") or ""),
        model=str(row.get("model") or ""),
    )
    row["estimated_cost_cny"] = cost if cost > 0 else None


def aggregate_cache_metrics(
    conn: sqlite3.Connection,
    *,
    where_sql: str,
    params: tuple[Any, ...],
) -> dict[str, Any]:
    """Sum cache tokens and estimate CNY savings using Aliyun / Volcengine list prices."""
    T = ObservabilityTable
    rows = conn.execute(
        f"""
        SELECT model, provider, cache_read_tokens, cache_creation_tokens, cache_miss_tokens, usage_json
        FROM {T.MODEL_INVOCATIONS}{where_sql}
        """,
        params,
    ).fetchall()

    read = create = miss = 0
    savings_cny = 0.0
    total_cost_cny = 0.0
    priced_rows = 0
    platform_counts: dict[str, int] = {"aliyun": 0, "volcengine": 0}

    for row in rows:
        model = str(row[0] or "").strip()
        provider = str(row[1] or "").strip()
        r, c, m = _row_cache_triplet(
            cache_read=row[2],
            cache_create=row[3],
            cache_miss=row[4],
            usage_json=row[5],
        )
        read += r
        create += c
        miss += m
        prompt = completion = 0
        raw_usage = row[5]
        if raw_usage:
            try:
                from evoflow.observability.queries import token_triplet_from_usage_payload

                u = json.loads(raw_usage) if isinstance(raw_usage, str) else raw_usage
                inp, out_t, _tot = token_triplet_from_usage_payload(u)
                prompt = int(inp or 0)
                completion = int(out_t or 0)
            except (json.JSONDecodeError, TypeError, ValueError):
                pass
        if prompt > 0 or completion > 0:
            total_cost_cny += estimate_row_request_cost_cny(
                prompt,
                completion,
                cache_read_tokens=r,
                cache_miss_tokens=m,
                cache_creation_tokens=c,
                provider=provider,
                model=model,
            )
        if r > 0:
            savings_cny += estimate_row_cache_savings_cny(r, provider=provider, model=model)
            priced_rows += 1
            platform_counts[detect_platform(provider, model)] += 1

    hit_rate = compute_cache_hit_rate(read, miss, create)
    dominant_platform = max(platform_counts, key=platform_counts.get) if priced_rows else "aliyun"
    sample_model = ""
    sample_provider = ""
    for row in rows:
        r, _, _ = _row_cache_triplet(cache_read=row[2], cache_create=row[3], cache_miss=row[4], usage_json=row[5])
        if r > 0:
            sample_model = str(row[0] or "")
            sample_provider = str(row[1] or "")
            break

    pricing_note = pricing_platform_label(sample_provider, sample_model) if read > 0 else ""
    if priced_rows > 1 and platform_counts.get("aliyun", 0) and platform_counts.get("volcengine", 0):
        pricing_note = "阿里云百炼 + 火山方舟官网价（按模型加权）"

    ref_rule = resolve_cache_price(sample_provider, sample_model) if read > 0 else None
    ref_savings_per_mtok = savings_cny_per_mtok(ref_rule) if ref_rule else None
    cost_after_cache = round(total_cost_cny, 4) if total_cost_cny > 0 else None
    savings_rounded = round(savings_cny, 4) if savings_cny > 0 else None
    full_price = round(total_cost_cny + savings_cny, 4) if (total_cost_cny > 0 or savings_cny > 0) else None

    return {
        "cache_read_tokens": read,
        "cache_creation_tokens": create,
        "cache_miss_tokens": miss,
        "cache_hit_rate": hit_rate,
        "cache_hit_rate_pct": round(hit_rate * 100, 1) if hit_rate is not None else None,
        "estimated_total_cost_cny": cost_after_cache,
        "estimated_full_price_cny": full_price,
        "estimated_savings_cny": savings_rounded,
        "estimated_savings_usd": None,
        "pricing_note": pricing_note,
        "pricing_platform": dominant_platform if read > 0 else None,
        "reference_savings_cny_per_mtok": ref_savings_per_mtok,
    }
