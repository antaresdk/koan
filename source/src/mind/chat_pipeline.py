"""
ChatPipeline — sliding window context builder for chat.

Replaces build_conversation_history() with temporal-decay context
that includes background events (reflections, tasks, digests) alongside
user messages, giving the LLM a full picture.

Design:
- Feed entries are classified into 3 visibility tiers (CHAT, NOTABLE, NOISE)
- Context detail decays with age (body → summary_medium → summary_short)
- Per-layer entry limits prevent context explosion
- Total budget: ~4800 tokens (~12000 chars)
"""

import time
from typing import List, Dict, Optional


# ═══════════════════════════════════════════════
#  Visibility tiers
# ═══════════════════════════════════════════════

CHAT_TYPES = {
    "user_message", "koan_response", "user_answer", "user_request",
}

NOTABLE_TYPES = {
    "task_done", "digest_done", "reflection", "insight_saved",
    "channel_message", "resource_connected",
}

# Everything else is NOISE and is excluded from context.

# ═══════════════════════════════════════════════
#  Context layers (temporal decay)
# ═══════════════════════════════════════════════

# (max_age_minutes, field, max_chars, allowed_types, max_entries)
CONTEXT_LAYERS = [
    (5,   "body",           2000, CHAT_TYPES | NOTABLE_TYPES, 10),
    (30,  "summary_medium",  500, CHAT_TYPES | NOTABLE_TYPES,  8),
    (120, "summary_short",   200, CHAT_TYPES | NOTABLE_TYPES,  6),
    (360, "summary_short",   200, CHAT_TYPES,                   4),
]

MAX_WINDOW_SECONDS = 360 * 60  # 6 hours
MAX_FEED_FETCH = 120           # cap SQL rows


def build_sliding_context(feed, now: float = None) -> str:
    """Build a sliding-window context string from recent feed entries.

    Args:
        feed: FeedManager instance with _db and get_last().
        now: Current epoch time (default: time.time()).

    Returns:
        Formatted context string ready to prepend to messages.
        Empty string if no relevant context found.
    """
    if not feed:
        return ""

    if now is None:
        now = time.time()

    entries = _fetch_recent(feed, now)
    if not entries:
        return ""

    # Bucket entries into layers
    layer_buckets: List[List[Dict]] = [[] for _ in CONTEXT_LAYERS]

    for entry in entries:
        age_min = (now - entry["ts"]) / 60
        etype = entry.get("type", "")

        # Find the matching layer (first whose max_age >= entry age)
        for i, (max_age, _field, _max_chars, allowed, _max_entries) in enumerate(CONTEXT_LAYERS):
            if age_min <= max_age and etype in allowed:
                layer_buckets[i].append(entry)
                break
        # If no layer matches → entry is too old or NOISE → skip

    # Build context parts, respecting per-layer limits
    parts = []
    for i, (max_age, field, max_chars, _types, max_entries) in enumerate(CONTEXT_LAYERS):
        bucket = layer_buckets[i]
        if not bucket:
            continue
        # Keep newest entries (they're sorted oldest→newest)
        bucket = bucket[-max_entries:]
        for entry in bucket:
            text = _get_entry_text(entry, field, max_chars)
            if text:
                label = _type_label(entry["type"])
                parts.append(f"[{label}] {text}")

    if not parts:
        return ""

    return (
        "КОНТЕКСТ (недавние события):\n"
        + "\n".join(parts)
        + "\n\n---\nТЕКУЩЕЕ СООБЩЕНИЕ:\n"
    )


def _fetch_recent(feed, now: float) -> List[Dict]:
    """Fetch feed entries within the sliding window."""
    cutoff = now - MAX_WINDOW_SECONDS

    # Prefer direct SQL for efficiency
    db = getattr(feed, '_db', None)
    if db:
        try:
            rows = db.execute(
                "SELECT * FROM feed_entries WHERE ts >= ? ORDER BY id ASC",
                (cutoff,),
            ).fetchall()
            from feed_manager import FeedManager
            return [FeedManager._row_to_entry(r) for r in rows[:MAX_FEED_FETCH]]
        except Exception:
            pass

    # Fallback: get_last and filter
    try:
        recent = feed.get_last(MAX_FEED_FETCH)
        return [e for e in recent if e.get("ts", 0) >= cutoff]
    except Exception:
        return []


def _get_entry_text(entry: Dict, field: str, max_chars: int) -> Optional[str]:
    """Extract text from entry using the specified field with fallback."""
    # For body field, prefer body then title
    if field == "body":
        text = entry.get("body", "") or entry.get("title", "") or ""
    elif field == "summary_medium":
        text = (entry.get("summary_medium", "")
                or entry.get("summary_short", "")
                or entry.get("title", "") or "")
    elif field == "summary_short":
        text = entry.get("summary_short", "") or entry.get("title", "") or ""
    else:
        text = entry.get("title", "") or ""

    text = text.strip()
    if not text:
        return None

    if len(text) > max_chars:
        text = text[:max_chars] + "…"

    return text


def _type_label(etype: str) -> str:
    """Human-readable label for entry type."""
    _LABELS = {
        "user_message": "Пользователь",
        "koan_response": "Koan",
        "user_answer": "Пользователь",
        "user_request": "Пользователь",
        "task_done": "Задача",
        "digest_done": "Дайджест",
        "reflection": "Рефлексия",
        "insight_saved": "Инсайт",
        "channel_message": "Канал",
        "resource_connected": "Ресурс",
    }
    return _LABELS.get(etype, etype)
