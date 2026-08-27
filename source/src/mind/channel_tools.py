"""Phase 6 slice 6a — public ``channel_read`` / ``channel_send`` tools.

Until now the only way for the agent to read or write a channel was to
call channel-specific plugins (``plugin:telegram_monitor``,
``plugin:web_fetch``, ...). Phase 6 introduces two **public, graph-owned**
tools that abstract every channel behind a single contract:

* :func:`channel_send` — outgoing message via an existing
  :class:`channel_adapter.ChannelRegistry`.
* :func:`channel_read` — recent incoming messages via a
  :class:`ChannelHistoryBuffer` (a bounded per-channel ring buffer).

Neither function depends on any specific channel implementation. Both
produce standardised ``{"success": bool, ...}`` result dicts compatible
with the ToolsManager dispatcher contract. Wiring into ``ToolsManager``
and ``GraphGateway`` is intentionally deferred to the next slice
(``Перевести Telegram path на channel_read/channel_send -> graph_gateway
-> telegram_monitor internal executor``); this slice ships the
primitives + JSON schemas + history buffer in isolation.

The :data:`CHANNEL_TOOL_SCHEMAS` mapping uses the same Ollama-compatible
shape as :mod:`tools.tool_schemas` so it can be merged into the tools
manifest one-to-one.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import asdict, is_dataclass
from typing import Any, Deque, Dict, Iterable, List, Mapping, Optional, Tuple

from channel_adapter import ChannelRegistry, IncomingMessage, OutgoingMessage


__all__ = [
    "DEFAULT_HISTORY_LIMIT",
    "DEFAULT_HISTORY_CAP",
    "MAX_HISTORY_LIMIT",
    "ChannelHistoryBuffer",
    "channel_read",
    "channel_send",
    "CHANNEL_TOOL_SCHEMAS",
]


DEFAULT_HISTORY_LIMIT = 20
MAX_HISTORY_LIMIT = 200
DEFAULT_HISTORY_CAP = 256


# --------------------------------------------------------------------------- #
# History buffer
# --------------------------------------------------------------------------- #


def _message_to_dict(message: Any) -> Dict[str, Any]:
    """Best-effort coerce ``IncomingMessage``/dict-like into a plain dict."""
    if isinstance(message, IncomingMessage):
        return {
            "channel": message.channel,
            "channel_id": message.channel_id,
            "text": message.text,
            "sender": message.sender,
            "message_id": message.message_id,
            "attachments": list(message.attachments or []),
            "reply_to": message.reply_to,
            "metadata": dict(message.metadata or {}),
            "received_at": float(message.received_at),
        }
    if isinstance(message, Mapping):
        return dict(message)
    if is_dataclass(message):
        return asdict(message)
    raise TypeError(f"Unsupported message type: {type(message)!r}")


class ChannelHistoryBuffer:
    """Per-(channel, channel_id) bounded ring buffer of incoming messages.

    The buffer stores *snapshots* (plain dicts), not the original
    ``IncomingMessage`` objects, so callers can persist or serialize them
    without holding adapter-internal state. New entries are appended on
    the right; the oldest is evicted on the left when the per-channel
    cap is exceeded.

    The buffer is intentionally naive: O(n) per ``read`` slice, no
    indexing, no filtering beyond ``channel_id``. Channel volumes in
    Koan are tiny (mostly user chat + small bot streams).
    """

    def __init__(self, *, cap: int = DEFAULT_HISTORY_CAP) -> None:
        if cap <= 0:
            raise ValueError("ChannelHistoryBuffer cap must be positive")
        self._cap = int(cap)
        self._queues: Dict[Tuple[str, str], Deque[Dict[str, Any]]] = {}
        self._lock = threading.RLock()

    @property
    def cap(self) -> int:
        return self._cap

    def record(self, message: Any) -> Dict[str, Any]:
        """Append a message snapshot to the appropriate queue.

        Returns the stored dict. Raises ``TypeError`` only on completely
        unsupported input types (not dict / dataclass / IncomingMessage).
        """
        snap = _message_to_dict(message)
        channel = str(snap.get("channel") or "")
        channel_id = str(snap.get("channel_id") or "")
        key = (channel, channel_id)
        with self._lock:
            queue = self._queues.get(key)
            if queue is None:
                queue = deque(maxlen=self._cap)
                self._queues[key] = queue
            queue.append(snap)
        return snap

    def list(
        self,
        *,
        channel: str,
        channel_id: str = "",
        limit: int = DEFAULT_HISTORY_LIMIT,
    ) -> List[Dict[str, Any]]:
        """Return up to ``limit`` most recent messages, oldest-first.

        ``channel_id=""`` returns messages for any id within ``channel``.
        ``limit`` is clamped to ``[0, MAX_HISTORY_LIMIT]``.
        """
        channel = str(channel or "")
        channel_id = str(channel_id or "")
        if not channel:
            return []
        if not isinstance(limit, int) or isinstance(limit, bool):
            limit = DEFAULT_HISTORY_LIMIT
        if limit <= 0:
            return []
        if limit > MAX_HISTORY_LIMIT:
            limit = MAX_HISTORY_LIMIT
        with self._lock:
            if channel_id:
                queue = self._queues.get((channel, channel_id))
                items = list(queue) if queue else []
            else:
                items = []
                for (ch, _cid), queue in self._queues.items():
                    if ch == channel:
                        items.extend(queue)
                items.sort(key=lambda r: r.get("received_at") or 0.0)
        if len(items) > limit:
            items = items[-limit:]
        return [dict(item) for item in items]

    def clear(self, *, channel: Optional[str] = None) -> int:
        """Drop buffered history. Returns the number of removed messages."""
        with self._lock:
            if channel is None:
                total = sum(len(q) for q in self._queues.values())
                self._queues.clear()
                return total
            removed = 0
            for key in list(self._queues.keys()):
                if key[0] == channel:
                    removed += len(self._queues[key])
                    self._queues.pop(key, None)
            return removed

    def attach(self, adapter: Any) -> None:
        """Wire this buffer to an adapter via its ``on_message`` callback.

        The adapter is expected to expose ``on_message(callback)`` (the
        :class:`BaseChannelAdapter` contract). Raises ``AttributeError``
        when wiring against an incompatible object.
        """
        if not hasattr(adapter, "on_message"):
            raise AttributeError(
                "ChannelHistoryBuffer.attach requires adapter.on_message"
            )
        adapter.on_message(self.record)


# --------------------------------------------------------------------------- #
# Public tool functions
# --------------------------------------------------------------------------- #


def _err(message: str) -> Dict[str, Any]:
    return {"success": False, "error": str(message)}


def channel_send(
    registry: Any,
    *,
    channel: str,
    text: str,
    channel_id: str = "",
    reply_to: str = "",
    action_id: int = 0,
    attachments: Optional[Iterable[Mapping[str, Any]]] = None,
    metadata: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Send ``text`` to ``channel`` via a :class:`ChannelRegistry`.

    Mirrors the dispatcher's standard tool result contract:
    ``{"success": bool, ...}``. Never raises; returns ``{"success":
    False, "error": ...}`` on any failure.
    """
    if registry is None:
        return _err("channel_send requires a registry")
    name = str(channel or "").strip()
    if not name:
        return _err("channel is required")
    if not isinstance(text, str) or not text:
        return _err("text is required")
    has_channel = getattr(registry, "has_channel", None)
    if callable(has_channel):
        try:
            if not has_channel(name):
                return _err(f"channel '{name}' is not registered")
        except Exception:
            pass
    try:
        action_id_int = int(action_id) if action_id else 0
    except Exception:
        action_id_int = 0
    message = OutgoingMessage(
        channel=name,
        channel_id=str(channel_id or ""),
        text=text,
        attachments=list(attachments or []),
        reply_to=str(reply_to or ""),
        action_id=action_id_int,
        metadata=dict(metadata or {}),
    )
    try:
        result = registry.send(name, message)
    except Exception as exc:
        return _err(f"send failed: {exc}")
    if result is None:
        return _err("registry returned no result")
    if not getattr(result, "success", False):
        return {
            "success": False,
            "error": getattr(result, "error", "send failed"),
            "channel": getattr(result, "channel", name),
        }
    return {
        "success": True,
        "channel": getattr(result, "channel", name) or name,
        "message_id": getattr(result, "message_id", "") or "",
        "elapsed": float(getattr(result, "elapsed", 0.0) or 0.0),
    }


def channel_read(
    history: Any,
    *,
    channel: str,
    channel_id: str = "",
    limit: int = DEFAULT_HISTORY_LIMIT,
) -> Dict[str, Any]:
    """Return up to ``limit`` recent incoming messages from ``channel``.

    ``history`` may be a :class:`ChannelHistoryBuffer` or any object
    exposing ``.list(channel=, channel_id=, limit=)``. Never raises;
    returns ``{"success": False, "error": ...}`` on any failure.
    """
    if history is None:
        return _err("channel_read requires a history buffer")
    name = str(channel or "").strip()
    if not name:
        return _err("channel is required")
    list_fn = getattr(history, "list", None)
    if not callable(list_fn):
        return _err("history.list is not callable")
    try:
        items = list_fn(channel=name, channel_id=str(channel_id or ""), limit=limit)
    except Exception as exc:
        return _err(f"history failed: {exc}")
    items = [dict(item) for item in (items or [])]
    return {
        "success": True,
        "channel": name,
        "channel_id": str(channel_id or ""),
        "count": len(items),
        "messages": items,
    }


# --------------------------------------------------------------------------- #
# JSON schemas — Ollama tool format
# --------------------------------------------------------------------------- #


def _function_schema(
    name: str,
    description: str,
    properties: Mapping[str, Mapping[str, Any]],
    required: Iterable[str] = (),
) -> Dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": dict(properties),
                "required": list(required),
            },
        },
    }


CHANNEL_TOOL_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "channel_send": _function_schema(
        "channel_send",
        (
            "Отправить текст в канал (gui, telegram, email, ...) через "
            "ChannelRegistry. Возвращает {success, channel, message_id, elapsed}."
        ),
        {
            "channel": {"type": "string", "description": "Тип канала: gui, telegram, email, ..."},
            "text": {"type": "string", "description": "Текст сообщения."},
            "channel_id": {"type": "string", "description": "ID получателя в канале (опционально)."},
            "reply_to": {"type": "string", "description": "ID сообщения, на которое отвечаем (опционально)."},
            "action_id": {"type": "integer", "description": "Koan action_id для трассировки (опционально)."},
            "attachments": {"type": "array", "description": "Список вложений (опционально).", "items": {"type": "object"}},
            "metadata": {"type": "object", "description": "Канал-специфичные поля (опционально)."},
        },
        required=("channel", "text"),
    ),
    "channel_read": _function_schema(
        "channel_read",
        (
            "Прочитать недавние входящие сообщения из канала. "
            "Возвращает {success, channel, channel_id, count, messages[]}."
        ),
        {
            "channel": {"type": "string", "description": "Тип канала: gui, telegram, email, ..."},
            "channel_id": {
                "type": "string",
                "description": "ID конкретного диалога (опционально; пусто — все диалоги канала).",
            },
            "limit": {
                "type": "integer",
                "description": f"Максимум сообщений (по умолчанию {DEFAULT_HISTORY_LIMIT}, верхняя граница {MAX_HISTORY_LIMIT}).",
                "default": DEFAULT_HISTORY_LIMIT,
            },
        },
        required=("channel",),
    ),
}
