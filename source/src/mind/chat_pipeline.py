"""
ChatPipeline — what the chat's model sees of the feed, in one of two modes.

Owner's word 2026-10-31: the chat is not a channel of its own but one with the feed. Koan sees what
it has just done — a reflection, a search, a task — and when the person writes on that subject it
goes on from there. Two modes, switched by the person:

- feed: every feed entry comes in, shortened to a line, in time order, so a change of context shows.
  The person's last exchange with Koan stays whole however much the feed brings after it: the
  feed adds context and does not push the conversation out.
- focus: only the conversation with the person.

The eyes come last, just before the message, in both modes: what the person is doing at the
computer now (eyes_context): in feed mode with the transitions before it, in focus the state alone.

Design:
- the newest entries are read, never the oldest of a window: the background writes hundreds an hour
- runs of one entry repeated are folded into one line with a count
- per-LLM-call telemetry (busy, done) is left out: the result it led to is in the feed itself
- the message being answered is in the feed already and is left out of the history
"""

import re
import time
from typing import Any, Dict, List, Optional, Sequence

from action import LLM_TELEMETRY_TYPES

# ═══════════════════════════════════════════════
#  Modes
# ═══════════════════════════════════════════════

MODES = ("feed", "focus")
DEFAULT_MODE = "feed"
CONFIG_KEY = "chat_context_mode"

CHAT_TYPES = {
    "user_message", "koan_response", "user_answer", "user_request",
}
PERSON_TYPES = {"user_message", "user_answer", "user_request"}

# One line a model call, with nothing the entry it produced does not say better.
TELEMETRY_TYPES = LLM_TELEMETRY_TYPES

FEED_FETCH = 400        # newest feed rows read for the stream
FEED_LINES = 60         # lines of the stream kept, the newest
FEED_LINE_CHARS = 140   # an event, shortened
TALK_LINE_CHARS = 600   # a turn of the conversation inside the stream
PINNED_CHARS = 3000     # the last exchange, whole up to this
FOCUS_FETCH = 60        # newest conversation rows read in focus
FOCUS_TURN_CHARS = 1500
FOCUS_BUDGET = 9000     # characters of conversation kept in focus, the newest
EYES_LINES = 10         # the eyes' transitions before now, in the feed mode

CURRENT = "\n---\nТЕКУЩЕЕ СООБЩЕНИЕ:\n"


def chat_mode(config: Optional[Dict[str, Any]]) -> str:
    """The mode the person chose, feed when none or an unknown one."""
    mode = str((config or {}).get(CONFIG_KEY) or "").strip().lower()
    return mode if mode in MODES else DEFAULT_MODE


def build_chat_history(feed: Any, mode: str = DEFAULT_MODE, current: str = "",
                       eyes: Optional[Dict[str, Any]] = None) -> str:
    """The history put before the person's message, in the mode chosen.

    Args:
        feed: FeedManager (its _db, or get_last()).
        mode: feed or focus.
        current: the message being answered; its own feed entry is left out.
        eyes: what the eyes say the person is doing (eyes_context.read), None when nobody watches.

    Returns:
        Text ending with the line that introduces the current message, or "" with no history.
    """
    parts = []
    if feed:
        body = _focus(feed, current) if mode == "focus" else _stream(feed, current)
        if body:
            parts.append(body)
    if eyes and eyes.get("now"):
        # Last before the message: what is going on right now is what the person writes from.
        parts.append(_eyes(eyes, mode))
    return "\n\n".join(parts) + "\n" + CURRENT if parts else ""


# ═══════════════════════════════════════════════
#  feed: the stream with the last exchange pinned
# ═══════════════════════════════════════════════

def _stream(feed: Any, current: str) -> str:
    entries = _without_current(_newest(feed, FEED_FETCH), current)
    talk = _without_current(_newest(feed, FOCUS_FETCH, CHAT_TYPES), current)
    pinned = _last_exchange(talk)
    lines: List[str] = []
    folded: List[List[Any]] = []  # [key, line, count]
    for entry in entries:
        etype = entry.get("type", "")
        if etype in TELEMETRY_TYPES:
            continue
        chat = etype in CHAT_TYPES
        text = _answer(entry) if etype == "koan_response" else _text(entry)
        if not text:
            continue
        text = _clip(text, TALK_LINE_CHARS if chat else FEED_LINE_CHARS)
        key = (etype, text)
        if folded and folded[-1][0] == key:
            folded[-1][2] += 1
            continue
        folded.append([key, f"[{_clock(entry)} {_type_label(etype)}] {text}", 1])
    for _, line, count in folded[-FEED_LINES:]:
        lines.append(line + (f" (×{count})" if count > 1 else ""))
    parts = []
    if lines:
        parts.append("ЛЕНТА — что Koan делал и что происходило, по времени, сжато (режим «фид»):\n"
                     + "\n".join(lines))
    if pinned:
        parts.append("ПОСЛЕДНИЙ РАЗГОВОР С ПОЛЬЗОВАТЕЛЕМ (держится в контексте, лента его не вытесняет):\n"
                     + "\n".join(_turn(entry, PINNED_CHARS) for entry in pinned))
    return "\n\n".join(parts)


def _last_exchange(talk: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The person's last message before the current one and Koan's answer after it."""
    for index in range(len(talk) - 1, -1, -1):
        if talk[index].get("type") in PERSON_TYPES:
            answer = next((e for e in talk[index + 1:] if e.get("type") == "koan_response"), None)
            return [talk[index]] + ([answer] if answer else [])
    return []


# ═══════════════════════════════════════════════
#  focus: the conversation only
# ═══════════════════════════════════════════════

def _focus(feed: Any, current: str) -> str:
    talk = _without_current(_newest(feed, FOCUS_FETCH, CHAT_TYPES), current)
    kept: List[str] = []
    spent = 0
    for entry in reversed(talk):
        line = _turn(entry, FOCUS_TURN_CHARS)
        if not line:
            continue
        if kept and spent + len(line) > FOCUS_BUDGET:
            break
        kept.append(line)
        spent += len(line)
    if not kept:
        return ""
    return ("РАЗГОВОР С ПОЛЬЗОВАТЕЛЕМ (режим «концентрация»: лента не показана):\n"
            + "\n".join(reversed(kept)))


# ═══════════════════════════════════════════════
#  The eyes: what the person is doing now
# ═══════════════════════════════════════════════

def _eyes(eyes: Dict[str, Any], mode: str) -> str:
    """The feed mode gets the transitions before now as well; focus gets now alone."""
    now = eyes.get("now") or {}
    line = (f"сейчас: {now.get('say') or now.get('now') or '?'}"
            + (f" · {now['process']}" if now.get("process") else "")
            + (f", {_duration(now['seconds'])}" if isinstance(now.get("seconds"), (int, float)) else ""))
    if mode == "focus":
        return f"ГЛАЗА — пользователь за компьютером, {line}"
    recent = [str(text) for text in (eyes.get("recent") or [])][-EYES_LINES:]
    return ("ГЛАЗА — что пользователь делает за компьютером, по времени (без заголовков окон и кадров):\n"
            + "\n".join(recent + [line]))


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} с"
    if seconds < 3600:
        return f"{seconds // 60} мин"
    return f"{seconds // 3600} ч {seconds % 3600 // 60} мин"


# ═══════════════════════════════════════════════
#  Entries
# ═══════════════════════════════════════════════

def _newest(feed: Any, limit: int, types: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """The newest entries, oldest first."""
    db = getattr(feed, "_db", None)
    if db:
        try:
            if types:
                marks = ",".join("?" for _ in types)
                rows = db.execute(f"SELECT * FROM feed_entries WHERE type IN ({marks}) ORDER BY id DESC LIMIT ?",
                                  (*sorted(types), limit)).fetchall()
            else:
                rows = db.execute("SELECT * FROM feed_entries ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            from feed_manager import FeedManager
            return [FeedManager._row_to_entry(row) for row in reversed(rows)]
        except Exception:
            pass
    try:
        recent = list(feed.get_last(limit if not types else limit * 10))
    except Exception:
        return []
    if types:
        recent = [e for e in recent if e.get("type") in types][-limit:]
    return recent


def _without_current(entries: List[Dict[str, Any]], current: str) -> List[Dict[str, Any]]:
    """Leaves out the newest person's entry when it is the message being answered."""
    wanted = " ".join((current or "").split())
    if not wanted:
        return entries
    for index in range(len(entries) - 1, -1, -1):
        if entries[index].get("type") in PERSON_TYPES:
            if " ".join(str(entries[index].get("title") or "").split()) == wanted:
                return entries[:index] + entries[index + 1:]
            break
    return entries


def _text(entry: Dict[str, Any]) -> str:
    """An entry in a line: its short summary, else its title, else its body."""
    for field in ("summary_short", "title", "body"):
        value = " ".join(str(entry.get(field) or "").split())
        if value:
            return value
    return ""


TOOL_LOG = re.compile(r"\n\s*---\s*\n\s*🔧")


def _answer(entry: Dict[str, Any]) -> str:
    """What Koan said, without the log of its tool calls the feed entry carries after it."""
    body = str(entry.get("body") or "")
    found = TOOL_LOG.search(body)
    said = (body[:found.start()] if found else body).strip()
    return " ".join(said.split()) if said else _text(entry)


def _turn(entry: Dict[str, Any], limit: int) -> str:
    etype = entry.get("type", "")
    text = _answer(entry) if etype == "koan_response" else " ".join(
        str(entry.get("title") or entry.get("body") or "").split())
    if not text:
        return ""
    who = "Koan" if etype == "koan_response" else f"Пользователь [{_clock(entry)}]"
    return f"{who}: {_clip(text, limit)}"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _clock(entry: Dict[str, Any]) -> str:
    stamp = str(entry.get("time") or "")
    if len(stamp) >= 16:
        return stamp[11:16]
    ts = entry.get("ts")
    return time.strftime("%H:%M", time.localtime(ts)) if isinstance(ts, (int, float)) else "--:--"


def _type_label(etype: str) -> str:
    """Human-readable label for entry type."""
    _LABELS = {
        "user_message": "Пользователь",
        "koan_response": "Koan",
        "user_answer": "Пользователь",
        "user_request": "Пользователь",
        "task_done": "Задача",
        "task_started": "Задача",
        "task_failed": "Задача не удалась",
        "plan_generated": "План",
        "digest_done": "Дайджест",
        "reflection": "Рефлексия",
        "review_created": "Ревью",
        "review_done": "Ревью",
        "learn_started": "Изучение",
        "insight_saved": "Инсайт",
        "channel_message": "Канал",
        "resource_connected": "Ресурс",
    }
    return _LABELS.get(etype, etype)
