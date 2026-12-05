"""Turn-tail Asset Hub recall — match **catalog titles only**, not file bodies.

**Default off.** Tier-0 already injects the full catalog; per-turn title match
duplicates that index and wastes tokens. Opt in with ``EVOFLOW_HUB_RECALL=1``
only if you need the old nudge.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from evoflow.assets.paths import EntityRef

logger = logging.getLogger(__name__)

_HUB_RECALL_TOP_K = 5
_HUB_RECALL_MAX_CHARS = 600


def hub_recall_enabled() -> bool:
    """Asset Hub turn-tail recall — **default off** (catalog already fully injected).

    Set ``EVOFLOW_HUB_RECALL=1`` to re-enable title-match hints.
    Independent of ``EVOFLOW_QUERY_RECALL`` (legacy SQLite / person-kernel archival).
    """
    raw = (os.getenv("EVOFLOW_HUB_RECALL") or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return False


_TOKEN_RE = re.compile(r"[\w\u4e00-\u9fff]{2,}", re.UNICODE)


def _query_needles(query: str, *, limit: int = 10) -> list[str]:
    """Whole query + tokens ≥2 chars for title substring match."""
    q = str(query or "").strip()
    if not q:
        return []
    needles: list[str] = [q[:80]]
    seen = {q[:80].lower()}
    for m in _TOKEN_RE.finditer(q):
        t = m.group(0)
        key = t.lower()
        if key in seen or len(t) < 2:
            continue
        seen.add(key)
        needles.append(t)
        if len(needles) >= limit:
            break
    return needles


def _title_haystack(path: str, title: str) -> str:
    """Match surface: path + stem + catalog title/label (no file body)."""
    stem = path.rsplit("/", 1)[-1].removesuffix(".md").removesuffix(".markdown")
    return f"{path} {stem} {title}".lower()


def _catalog_title_rows(entity: EntityRef) -> list[tuple[str, str]]:
    """``(path, title)`` from Tier-0 catalog sources only."""
    rows: list[tuple[str, str]] = []
    try:
        from evoflow.assets.catalog import (
            list_craft_catalog,
            list_episode_catalog,
            list_fact_catalog,
            list_journal_catalog,
        )
    except Exception:
        logger.debug("hub recall: catalog import failed", exc_info=True)
        return rows

    def _one_label(*parts: Any) -> str:
        """Single human label for display — do not join name/filename (shown separately)."""
        for p in parts:
            s = str(p or "").strip()
            if s:
                return s
        return ""

    def _name(p: str) -> str:
        return p.replace("\\", "/").rsplit("/", 1)[-1] if p else p

    try:
        for r in list_craft_catalog(entity):
            path = str(r.get("path") or "").strip()
            # Display: description only; filename is rendered separately as `name`.
            # Match haystack still covers path/stem via _title_haystack.
            title = _one_label(r.get("description"), r.get("name"), _name(path))
            if path:
                rows.append((path, title or _name(path)))
        for r in list_fact_catalog(entity):
            path = str(r.get("path") or "").strip()
            title = _one_label(r.get("title"), r.get("summary"), _name(path))
            if path:
                rows.append((path, title or _name(path)))
        for r in list_episode_catalog(entity):
            path = str(r.get("path") or "").strip()
            title = _one_label(r.get("title"), r.get("summary"), _name(path))
            if path:
                rows.append((path, title or _name(path)))
        for r in list_journal_catalog(entity):
            path = str(r.get("path") or "").strip()
            title = _one_label(r.get("title"), r.get("summary"), _name(path))
            if path:
                rows.append((path, title or _name(path)))
    except Exception:
        logger.debug("hub recall: catalog list failed", exc_info=True)

    # Pending inbox notes (pre-Phase2) — so mid-chat ``assets note`` can match next turn.
    try:
        from evoflow.assets.catalog import parse_frontmatter
        from evoflow.assets.paths import entity_root

        notes_dir = entity_root(entity.normalized()) / "memory" / "_inbox" / "notes"
        if notes_dir.is_dir():
            files = sorted(
                (p for p in notes_dir.glob("*.md") if p.is_file() and p.name.lower() != "readme.md"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:12]
            for path in files:
                try:
                    raw = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                _meta, body = parse_frontmatter(raw)
                preview_lines = [ln.strip() for ln in str(body or "").splitlines() if ln.strip()]
                title = " ".join(preview_lines)[:80] if preview_lines else path.stem
                rel = f"memory/_inbox/notes/{path.name}"
                rows.append((rel, title))
    except Exception:
        logger.debug("hub recall: inbox notes skipped", exc_info=True)
    return rows

def _score_title(haystack: str, needles: list[str]) -> int:
    """Higher = more needle hits; 0 = no match. First needle (whole query) weighs more."""
    if not needles:
        return 0
    score = 0
    for i, n in enumerate(needles):
        if n.lower() in haystack:
            score += 3 if i == 0 else 1
    return score


def format_hub_asset_recall(
    entity: EntityRef,
    query: str,
    *,
    top_k: int = _HUB_RECALL_TOP_K,
    max_chars: int = _HUB_RECALL_MAX_CHARS,
) -> str:
    """Match ``query`` against catalog titles/paths only; return path·title list or \"\"."""
    q = str(query or "").strip()
    if not q or len(q) < 2:
        return ""
    low = q.lower().strip("?!！？。．… \t")
    if low in {"你好", "您好", "在吗", "hi", "hello", "嘿", "嗯", "ok", "好的", "谢谢"}:
        return ""

    needles = _query_needles(q)
    if not needles:
        return ""

    scored: list[tuple[int, str, str]] = []
    for path, title in _catalog_title_rows(entity):
        sc = _score_title(_title_haystack(path, title), needles)
        if sc <= 0:
            continue
        scored.append((sc, path, title))
    if not scored:
        return ""

    scored.sort(key=lambda t: (-t[0], t[1]))
    picked = scored[: max(1, int(top_k))]

    lines: list[str] = [
        "<!-- ASSET HUB RECALL — title match only; read these filenames if relevant -->",
        "下列资产标题与本轮用户话匹配。需要细节 → `assets(action=read, path=该文件名)`（勿凭空编）。",
    ]
    used = 0
    budget = max(120, int(max_chars))
    for _sc, path, title in picked:
        # Catalog / recall inject basename only; assets read resolves under the entity.
        name = path.replace("\\", "/").rsplit("/", 1)[-1] if path else path
        block = f"- `{name}` · {title}".rstrip()
        if used + len(block) > budget and used > 0:
            break
        lines.append(block)
        used += len(block)

    if len(lines) <= 2:
        return ""
    lines.append("<!-- END ASSET HUB RECALL -->")
    return "\n".join(lines).strip()
