"""
KoanSelfChannel — M1.4: the Koan channel as a messenger view.

This is deliberately a *projection*, not new storage. Messages are
read from ``chat_store`` (types ``user_message`` / ``koan_response``)
and presented in the ``channel_message`` shape expected by the new
messenger UI.

The agent loop that used to live in `agent_service.agent_loop` (removed
in b756829) is NOT touched by this adapter — outgoing user messages
continue to flow through `/api/chat` (today: `gui_server.py:2044`
`_h_chat` -> queue -> `executor.py:676` `_execute_react_loop`). This
adapter only provides:

1. ``ensure_channel(store)`` — make sure ``koan:self`` exists in
   ``ChannelStore`` with the right metadata (icon, category=koan, pinned).
2. ``list_messages(limit, before_id)`` — read chat_store and project
   its entries into ``channel_message``-like dicts for the GUI.
3. ``unread_count()`` — always 0 for the Koan channel (there is no
   asynchronous "incoming" Koan output in the classic sense).

Design notes
------------
- We intentionally don't write to ``channel_message`` for ``koan:self``
  to avoid double bookkeeping. ``channel_message`` is the native
  storage for *external* channels (email, matrix, ...); the Koan
  channel is a façade over the conversational entity store.
- If more advanced features are needed later (replies, threading,
  reactions) the projection layer can be extended without touching
  the agent loop.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .store import ChannelStore
from .protocol import (
    ChannelAdapterMixin,
    Capabilities,
    ExecuteResult,
    FetchedEvents,
)


# Stable identifier — used by GUI and ChannelRegistry.
KOAN_SELF_KEY = "koan:self"
KOAN_SELF_CATEGORY = "koan"


class KoanSelfChannel(ChannelAdapterMixin):
    """Thin projection adapter for the Koan self channel.

    Args:
        chat_store: Existing ChatStore (chat_store.py).
    """

    __slots__ = ("_chat",)

    channel_key: str = KOAN_SELF_KEY
    channel_type: str = "koan"

    def __init__(self, chat_store: Any):
        self._chat = chat_store

    # ────────────────────────────────────────
    #  Bootstrap
    # ────────────────────────────────────────

    def ensure_channel(
        self,
        store: ChannelStore,
        *,
        title: str = "Koan",
        icon: str = "🧠",
        description: str = "Разговор с Koan — основной канал.",
    ) -> Dict[str, Any]:
        """Make sure the Koan channel exists in ``store`` and is pinned."""
        return store.register_channel(
            channel_key=self.channel_key,
            title=title,
            category=KOAN_SELF_CATEGORY,
            adapter="koan_self",
            icon=icon,
            description=description,
            pinned=True,
            sort_weight=100,
        )

    # ────────────────────────────────────────
    #  Projection
    # ────────────────────────────────────────

    def list_messages(
        self,
        *,
        limit: int = 50,
        before_id: int = 0,
        channel: str = "gui",
    ) -> List[Dict[str, Any]]:
        """Return chat messages projected to channel_message shape.

        Messages are chronological (oldest first) so the GUI can append
        them directly. ``before_id`` filters to entries with entity ID
        below the given value (pagination towards older messages).
        """
        session_id = self._chat.current_session(channel)
        raw = self._chat.get_session_history(session_id, limit=max(limit * 2, 100))
        raw.sort(key=lambda m: int(m.get("id", 0)))

        projected: List[Dict[str, Any]] = []
        for entry in raw:
            if before_id and int(entry.get("id", 0)) >= int(before_id):
                continue
            projected.append(self._project(entry))

        # Keep only the most recent ``limit`` items, preserving order.
        if limit and len(projected) > limit:
            projected = projected[-limit:]
        return projected

    def unread_count(self) -> int:
        """The Koan channel has no asynchronous unread stream."""
        return 0

    # ────────────────────────────────────────
    #  ChannelAdapter Protocol (M1.3)
    # ────────────────────────────────────────

    def describe_capabilities(self) -> Capabilities:
        return Capabilities(
            can_fetch=True,
            can_send=True,
            can_list_sub_channels=False,
            needs_auth=False,
            attachments=False,
            threads=False,
            read_markers=False,
            extra={"delivery": "/api/chat", "projection_of": "chat_store"},
        )

    def fetch_events(
        self, *, cursor: str = "", limit: int = 50,
    ) -> FetchedEvents:
        """Return recent chat messages as adapter events.

        ``cursor`` is interpreted as the ``before_id`` pagination hint.
        """
        before = int(cursor) if cursor and cursor.isdigit() else 0
        msgs = self.list_messages(limit=limit, before_id=before)
        next_cursor = str(msgs[0]["id"]) if msgs else ""
        return FetchedEvents(
            events=msgs,
            next_cursor=next_cursor,
            has_more=bool(msgs) and len(msgs) >= limit,
        )

    def execute(
        self, command: str, args: Optional[Dict[str, Any]] = None,
    ) -> ExecuteResult:
        """Surface ``/api/chat`` as the canonical send path.

        The Koan channel does not accept messages through the generic
        adapter path — GUI clients must use the existing streaming chat
        endpoint. This returns a structured hint instead of raising so
        that agents can react gracefully.
        """
        if command == "send":
            return ExecuteResult(
                success=False,
                error="Use /api/chat (SSE stream) for koan:self",
                result={"delegate": "/api/chat"},
            )
        return ExecuteResult(
            success=False,
            error=f"Unsupported command: {command!r}",
        )

    # ────────────────────────────────────────
    #  Internals
    # ────────────────────────────────────────

    @staticmethod
    def _project(entry: Dict[str, Any]) -> Dict[str, Any]:
        """Convert a chat_store entry → channel_message-shaped dict."""
        type_id = entry.get("type_id", "")
        data = entry.get("data", {}) or {}

        if type_id == "user_message":
            direction = "out"
            sender = data.get("sender") or "user"
        elif type_id == "koan_response":
            direction = "in"
            sender = "koan"
        else:
            direction = "sys"
            sender = type_id or "system"

        return {
            "id": entry.get("id"),
            "title": entry.get("title", ""),
            "description": entry.get("description", ""),
            "created_at": entry.get("created_at", ""),
            "type_id": "channel_message",
            "data": {
                "channel_key": KOAN_SELF_KEY,
                "direction": direction,
                "sender": sender,
                "source_type": type_id,
                "session_id": data.get("session_id", ""),
                "tools_used": data.get("tools_used", ""),
                "steps": data.get("steps", 0),
                "read": True,
            },
        }
