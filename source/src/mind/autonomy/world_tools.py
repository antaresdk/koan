"""High-level world-model readers (Phase 5 integration layer).

Pure DI module. Takes EntityManager-shaped callables and returns compact
dict payloads suitable for tool-call results. No LLM inside; the goal is
to give the agent a single cheap call (`world_context_for`) that fans
out to facts, episodes and inventory and returns a token-bounded
summary plus the list of `world_fact_ids` for the reuse signal.

Wiring into actual tool dispatcher and `agent_executor_v2` reuse-signal
post-processor lives outside this module — the roadmap explicitly marks
that path as "high-risk hot path" and gates it behind a feature flag.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

# Token-budget heuristic: ~4 chars/token for mixed RU/EN text.
CHARS_PER_TOKEN = 4
DEFAULT_BUDGET_TOKENS = 2000
DEFAULT_FACTS_LIMIT = 12
DEFAULT_EPISODES_LIMIT = 5
DEFAULT_INVENTORY_LIMIT = 8


# ────────────────────────────────────────────────
#  Dataclasses
# ────────────────────────────────────────────────

@dataclass(frozen=True)
class WorldContext:
    summary: str
    world_fact_ids: tuple
    episode_ids: tuple
    inventory_ids: tuple
    truncated: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "summary": self.summary,
            "world_fact_ids": list(self.world_fact_ids),
            "episode_ids": list(self.episode_ids),
            "inventory_ids": list(self.inventory_ids),
            "truncated": self.truncated,
        }


# ────────────────────────────────────────────────
#  Internal helpers
# ────────────────────────────────────────────────

def _list(list_entries: Callable[..., Dict[str, Any]], type_id: str) -> List[Dict[str, Any]]:
    res = list_entries(type_id, fields=["*"]) or {}
    return list(res.get("items", []))


def _matches(query: str, *fields: str) -> bool:
    if not query:
        return True
    q = query.lower()
    for field_value in fields:
        if not field_value:
            continue
        if q in str(field_value).lower():
            return True
    return False


def _confidence(entry: Dict[str, Any]) -> float:
    return float(entry.get("data", {}).get("confidence", 0.0) or 0.0)


def _use_count(entry: Dict[str, Any]) -> int:
    return int(entry.get("data", {}).get("use_count", 0) or 0)


def _score_fact(entry: Dict[str, Any]) -> float:
    # Sort key: prefer used + confident facts.
    return _confidence(entry) * (1.0 + 0.2 * _use_count(entry))


def _format_fact_line(entry: Dict[str, Any]) -> str:
    data = entry.get("data") or {}
    subject = data.get("subject", "?")
    predicate = data.get("predicate", "?")
    value = data.get("value", "?")
    conf = _confidence(entry)
    return f"- [{conf:.2f}] {subject} {predicate} {value}"


def _format_episode_line(entry: Dict[str, Any]) -> str:
    data = entry.get("data") or {}
    summary = data.get("summary") or entry.get("title") or "?"
    kind = data.get("kind", "episode")
    return f"- ({kind}) {summary}"


def _format_inventory_line(entry: Dict[str, Any]) -> str:
    data = entry.get("data") or {}
    kind = data.get("kind", "item")
    label = data.get("surface_label") or entry.get("title") or data.get("dedup_key", "?")
    seen = data.get("seen_count", 0)
    return f"- ({kind}) {label} [seen={seen}]"


def _budget_chars(budget_tokens: int) -> int:
    return max(200, int(budget_tokens) * CHARS_PER_TOKEN)


# ────────────────────────────────────────────────
#  Public API
# ────────────────────────────────────────────────

def world_facts_about(
    subject: str,
    *,
    list_entries: Callable[..., Dict[str, Any]],
    type_id: str = "world_fact",
    limit: int = DEFAULT_FACTS_LIMIT,
) -> List[Dict[str, Any]]:
    """Return facts whose subject/predicate/value contains `subject`."""
    facts = _list(list_entries, type_id)
    matched = []
    for f in facts:
        data = f.get("data") or {}
        if _matches(
            subject,
            data.get("subject", ""),
            data.get("predicate", ""),
            str(data.get("value", "")),
        ):
            matched.append(f)
    matched.sort(key=_score_fact, reverse=True)
    return matched[: max(0, int(limit))]


def episodes_for_subject(
    subject: str,
    *,
    list_entries: Callable[..., Dict[str, Any]],
    type_id: str = "episode",
    limit: int = DEFAULT_EPISODES_LIMIT,
    recent_only: bool = True,
) -> List[Dict[str, Any]]:
    """Return episodes mentioning `subject` in title/summary."""
    eps = _list(list_entries, type_id)
    matched = []
    for ep in eps:
        data = ep.get("data") or {}
        if _matches(
            subject,
            ep.get("title", ""),
            data.get("summary", ""),
            data.get("primary_tool", ""),
        ):
            matched.append(ep)
    if recent_only:
        # Sort by ts_end descending if available, otherwise by id.
        def _ts(ep):
            return ep.get("data", {}).get("ts_end") or ep.get("id", 0)
        matched.sort(key=_ts, reverse=True)
    return matched[: max(0, int(limit))]


def inventory_lookup(
    query: str,
    *,
    list_entries: Callable[..., Dict[str, Any]],
    type_id: str = "inventory_item",
    limit: int = DEFAULT_INVENTORY_LIMIT,
) -> List[Dict[str, Any]]:
    """Return inventory items matching `query` in title/label/dedup_key."""
    items = _list(list_entries, type_id)
    matched = []
    for it in items:
        data = it.get("data") or {}
        if _matches(
            query,
            it.get("title", ""),
            data.get("surface_label", ""),
            data.get("dedup_key", ""),
            data.get("kind", ""),
        ):
            matched.append(it)
    matched.sort(key=lambda e: int(e.get("data", {}).get("seen_count", 0) or 0), reverse=True)
    return matched[: max(0, int(limit))]


def signal_window_recent(
    *,
    signal_window,
    seconds: int = 60,
    kinds: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Read-only slice of in-memory signal window. Returns raw events."""
    if signal_window is None:
        return []
    import time
    now_ts = time.time()
    events = []
    try:
        events = list(signal_window.range(now_ts - max(1, int(seconds)), now_ts))
    except Exception:
        return []
    if kinds:
        kinds_set = {str(k) for k in kinds}
        events = [e for e in events if e.get("kind") in kinds_set]
    return events


def world_fact_record_use(
    fact_ids: Sequence[int],
    *,
    get_entry: Callable[..., Dict[str, Any]],
    update_entry: Callable[..., Dict[str, Any]],
    type_id: str = "world_fact",
    now_iso: Optional[str] = None,
) -> int:
    """Bump `use_count` and `last_used_ts` for the given facts. Returns count."""
    if not fact_ids:
        return 0
    if now_iso is None:
        from datetime import datetime, timezone
        now_iso = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
    bumped = 0
    for fid in fact_ids:
        try:
            res = get_entry(type_id, int(fid))
        except Exception:
            continue
        if not res or not res.get("success"):
            continue
        entry = res.get("entry") or {}
        data = dict(entry.get("data") or {})
        data["use_count"] = int(data.get("use_count", 0) or 0) + 1
        data["last_used_ts"] = now_iso
        try:
            update_entry(type_id, int(fid), data=data)
            bumped += 1
        except Exception:
            continue
    return bumped


def curiosity_propose(
    *,
    subject: str,
    gap_kind: str,
    reason: str,
    add_entry: Callable[..., Dict[str, Any]],
    list_entries: Callable[..., Dict[str, Any]],
    type_id: str = "curiosity_candidate",
    score: float = 0.5,
) -> Optional[int]:
    """Add a curiosity candidate proposed by the agent. Idempotent on (gap_kind, subject)."""
    if not subject or not gap_kind:
        return None
    existing = _list(list_entries, type_id)
    for cand in existing:
        data = cand.get("data") or {}
        if data.get("gap_kind") == gap_kind and data.get("subject") == subject:
            return int(cand.get("id"))
    payload = {
        "subject": subject,
        "gap_kind": gap_kind,
        "reason": reason,
        "score": float(max(0.0, min(1.0, score))),
        "attempts": 0,
        "last_outcome": "pending",
        "created_via": "agent_proposal",
    }
    res = add_entry(type_id, f"{gap_kind}:{subject}", reason or "", payload)
    if res and res.get("success"):
        return int(res.get("entry", {}).get("id"))
    return None


def world_context_for(
    query: str,
    *,
    list_entries: Callable[..., Dict[str, Any]],
    budget_tokens: int = DEFAULT_BUDGET_TOKENS,
    fact_type_id: str = "world_fact",
    episode_type_id: str = "episode",
    inventory_type_id: str = "inventory_item",
) -> WorldContext:
    """Build a compact world-model summary for `query` under a token budget.

    Returns dataclass with (summary, world_fact_ids, episode_ids, inventory_ids).
    The agent should record `world_fact_ids` as `metadata.used_world_fact_ids`
    for the reuse signal.
    """
    facts = world_facts_about(query, list_entries=list_entries, type_id=fact_type_id)
    episodes = episodes_for_subject(query, list_entries=list_entries, type_id=episode_type_id)
    inventory = inventory_lookup(query, list_entries=list_entries, type_id=inventory_type_id)

    char_budget = _budget_chars(budget_tokens)
    sections: List[str] = []
    fact_ids: List[int] = []
    ep_ids: List[int] = []
    inv_ids: List[int] = []
    truncated = False
    consumed = 0

    def _add_line(line: str) -> bool:
        nonlocal consumed, truncated
        if consumed + len(line) + 1 > char_budget:
            truncated = True
            return False
        sections.append(line)
        consumed += len(line) + 1
        return True

    if facts:
        if not _add_line("WORLD FACTS:"):
            return WorldContext("", (), (), (), truncated=True)
        for f in facts:
            line = _format_fact_line(f)
            if not _add_line(line):
                break
            fact_ids.append(int(f.get("id")))

    if episodes and not truncated:
        _add_line("")
        if _add_line("RECENT EPISODES:"):
            for ep in episodes:
                line = _format_episode_line(ep)
                if not _add_line(line):
                    break
                ep_ids.append(int(ep.get("id")))

    if inventory and not truncated:
        _add_line("")
        if _add_line("INVENTORY:"):
            for it in inventory:
                line = _format_inventory_line(it)
                if not _add_line(line):
                    break
                inv_ids.append(int(it.get("id")))

    summary = "\n".join(sections).strip()
    return WorldContext(
        summary=summary,
        world_fact_ids=tuple(fact_ids),
        episode_ids=tuple(ep_ids),
        inventory_ids=tuple(inv_ids),
        truncated=truncated,
    )


__all__ = [
    "WorldContext",
    "world_context_for",
    "world_facts_about",
    "episodes_for_subject",
    "inventory_lookup",
    "signal_window_recent",
    "world_fact_record_use",
    "curiosity_propose",
]
