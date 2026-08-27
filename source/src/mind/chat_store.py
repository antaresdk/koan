"""
Chat Store — Этап C2: Chat as Entity.

Unified storage for chat sessions and messages as entity types.
Replaces scattered feed+JSON conversation storage with EntityManager-backed
persistence, enabling FTS5 search, RAG indexing, and parent-chain threading.

Architecture:
    user_message (passive)  → EntityManager, no lifecycle
    koan_response (passive) → EntityManager, updated in place by chat flow

    Session grouping: data.session_id = "sess_YYYY_MM_DD_NNN"
    Threading: parent_id chains (user→koan→user→koan)

Usage:
    from chat_store import ChatStore

    store = ChatStore(entity_manager)
    msg = store.save_user_message("Hello Koan", channel="gui")
    resp = store.start_response(msg["id"], channel="gui")
    store.complete_response(resp["id"], text="Hi!", tools_used=["read_file"])
    history = store.get_session_history(msg["data"]["session_id"])
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional, Sequence


# ════════════════════════════════════════════
#  Session ID generator
# ════════════════════════════════════════════

def make_session_id(*, prefix: str = "sess", timestamp: Optional[float] = None) -> str:
    """Generate a deterministic session ID.

    Format: sess_YYYY_MM_DD_HHmm
    Example: sess_2025_07_20_1435

    Args:
        prefix:     ID prefix (default "sess").
        timestamp:  Unix timestamp (defaults to now).
    """
    ts = timestamp or time.time()
    t = time.localtime(ts)
    return f"{prefix}_{t.tm_year:04d}_{t.tm_mon:02d}_{t.tm_mday:02d}_{t.tm_hour:02d}{t.tm_min:02d}"


# ════════════════════════════════════════════
#  Chat context builder
# ════════════════════════════════════════════

def build_chat_context(
    messages: Sequence[dict],
    *,
    max_chars: int = 24000,
    max_messages: int = 50,
    include_tools: bool = False,
) -> str:
    """Build an LLM-ready context string from a message history.

    Creates a chronological conversation transcript from entity entries.
    Truncates from the beginning (keeps recent messages) if over budget.

    Args:
        messages:     List of entity dicts (user_message or koan_response)
                      ordered chronologically.
        max_chars:    Maximum total characters in the context.
        max_messages: Maximum number of messages to include.
        include_tools: Include tools_used info in koan responses.

    Returns:
        Formatted context string ready for LLM system prompt.
    """
    if not messages:
        return ""

    # Limit by count first
    recent = messages[-max_messages:] if len(messages) > max_messages else messages

    parts: list[str] = []
    total_chars = 0

    for msg in reversed(recent):
        type_id = msg.get("type_id", "")
        title = msg.get("title", "")
        desc = msg.get("description", "")
        data = msg.get("data", {}) or {}

        if type_id == "user_message":
            role = "User"
            text = desc or title
        elif type_id == "koan_response":
            role = "Koan"
            text = desc or title
            if include_tools and data.get("tools_used"):
                text += f"\n[Tools: {data['tools_used']}]"
        else:
            continue

        line = f"{role}: {text}"

        if total_chars + len(line) > max_chars:
            break

        parts.append(line)
        total_chars += len(line) + 1  # +1 for newline

    parts.reverse()
    return "\n".join(parts)


# ════════════════════════════════════════════
#  Session summary
# ════════════════════════════════════════════

@dataclass(slots=True)
class SessionInfo:
    """Summary of a chat session.

    Attributes:
        session_id:      Session identifier.
        message_count:   Total messages in session.
        user_count:      Number of user messages.
        koan_count:      Number of Koan responses.
        first_at:        Timestamp of first message.
        last_at:         Timestamp of last message.
        channel:         Primary channel used.
        preview:         First user message text (truncated).
    """
    session_id: str = ""
    message_count: int = 0
    user_count: int = 0
    koan_count: int = 0
    first_at: str = ""
    last_at: str = ""
    channel: str = ""
    preview: str = ""


# ════════════════════════════════════════════
#  Chat Store
# ════════════════════════════════════════════

class ChatStore:
    """Entity-backed chat session and message storage.

    Provides high-level operations for chat management:
    - Save user messages and Koan responses as entities
    - Session grouping and history retrieval
    - Cross-session search via FTS5
    - Context building for LLM

    Args:
        entity_manager: EntityManager with CRUD operations.
    """

    __slots__ = ("_em", "_session_cache")

    # Type IDs
    USER_MSG = "user_message"
    KOAN_RESP = "koan_response"

    def __init__(self, entity_manager):
        self._em = entity_manager
        self._session_cache: dict[str, str] = {}  # channel → current session_id

    # ════════════════════════════════════════
    #  Type bootstrapping
    # ════════════════════════════════════════

    def ensure_types(self) -> None:
        """Create entity types if they don't exist.

        Safe to call multiple times — idempotent.
        """
        if not self._em.has_type(self.USER_MSG):
            self._em.create_type(
                self.USER_MSG, "Сообщения пользователя",
                description="Сообщения от пользователя в чат-сессиях.",
                icon="💬",
            )
        if not self._em.has_type(self.KOAN_RESP):
            self._em.create_type(
                self.KOAN_RESP, "Ответы Koan",
                description="Ответы Koan на сообщения пользователя.",
                icon="🤖",
            )

    # ════════════════════════════════════════
    #  Session management
    # ════════════════════════════════════════

    def current_session(self, channel: str = "gui") -> str:
        """Get or create a session ID for the given channel.

        Returns the cached session if one was explicitly started
        or previously auto-generated. Creates a new session ID
        only if no session exists for this channel.
        """
        cached = self._session_cache.get(channel)
        if cached:
            return cached

        new_id = make_session_id()
        self._session_cache[channel] = new_id
        return new_id

    def start_session(
        self,
        channel: str = "gui",
        *,
        session_id: Optional[str] = None,
    ) -> str:
        """Explicitly start a new session. Returns the session ID."""
        sid = session_id or make_session_id()
        self._session_cache[channel] = sid
        return sid

    # ════════════════════════════════════════
    #  Message saving
    # ════════════════════════════════════════

    def save_user_message(
        self,
        text: str,
        *,
        channel: str = "gui",
        sender: str = "user",
        session_id: Optional[str] = None,
        parent_id: int = 0,
        channel_message_id: str = "",
        keywords: Optional[list[str]] = None,
        context_refs: Optional[list[int]] = None,
        metadata: Optional[dict] = None,
    ) -> dict:
        """Save a user message as an entity.

        Args:
            text:       Message text.
            channel:    Source channel.
            sender:     Sender identifier.
            session_id: Session ID (auto-generated if not provided).
            parent_id:  Parent message ID (for threading).
            channel_message_id: Channel-native message ID.
            keywords:   Auto-extracted keywords.
            context_refs: Referenced entity IDs.
            metadata:   Additional channel-specific data.

        Returns:
            Dict with success, entry (the saved entity).
        """
        sid = session_id or self.current_session(channel)

        # Truncate title to a sensible preview length
        title = text[:100].strip()
        if len(text) > 100:
            title += "…"

        data: dict[str, Any] = {
            "channel": channel,
            "session_id": sid,
            "sender": sender,
        }
        if channel_message_id:
            data["channel_message_id"] = channel_message_id
        if keywords:
            data["keywords"] = keywords
        if context_refs:
            data["context_refs"] = context_refs
        if metadata:
            data.update(metadata)

        result = self._em.add_entry(
            self.USER_MSG,
            title=title,
            description=text,
            data=data,
        )

        # Set parent_id if provided (via update since add_entry may not support it)
        if result.get("success") and parent_id:
            entry = result["entry"]
            self._em.update_entry(
                self.USER_MSG, entry["id"],
                data={"parent_id": parent_id},
            )

        return result

    def start_response(
        self,
        user_message_id: int,
        *,
        channel: str = "gui",
        session_id: Optional[str] = None,
    ) -> dict:
        """Create a placeholder Koan response entry for the current chat turn.

        Call complete_response() when the final text is ready, or fail_response()
        to store an error marker without routing the entry through lifecycle timeouts.

        Args:
            user_message_id:  ID of the user message being responded to.
            channel:          Target channel.
            session_id:       Session ID (auto from user message if not given).

        Returns:
            Dict with success, entry (the response entity).
        """
        sid = session_id or self.current_session(channel)

        data: dict[str, Any] = {
            "channel": channel,
            "session_id": sid,
            "user_message_id": user_message_id,
            "steps": 0,
            "tools_used": "",
        }

        result = self._em.add_entry(
            self.KOAN_RESP,
            title="Koan отвечает...",
            description="",
            data=data,
        )
        return result

    def complete_response(
        self,
        response_id: int,
        *,
        text: str = "",
        tools_used: Optional[list[str]] = None,
        steps: int = 0,
        used_entities: Optional[list[int]] = None,
        context_summary: str = "",
    ) -> dict:
        """Mark a Koan response as completed.

        Updates the response entity with final content and metadata.
        """
        # Truncate title
        title = text[:100].strip() if text else "Ответ Koan"
        if text and len(text) > 100:
            title += "…"

        update_data: dict[str, Any] = {}
        if tools_used:
            update_data["tools_used"] = ", ".join(tools_used)
        if steps:
            update_data["steps"] = steps
        if used_entities:
            update_data["used_entities"] = used_entities
        if context_summary:
            update_data["context_summary"] = context_summary

        result = self._em.update_entry(
            self.KOAN_RESP, response_id,
            title=title,
            description=text,
            data=update_data,
        )
        return result

    def fail_response(
        self,
        response_id: int,
        *,
        error: str = "",
    ) -> dict:
        """Mark a Koan response as failed."""
        return self._em.update_entry(
            self.KOAN_RESP, response_id,
            title="Ошибка ответа",
            data={"error": error},
        )

    # ════════════════════════════════════════
    #  History retrieval
    # ════════════════════════════════════════

    def get_session_history(
        self,
        session_id: str,
        *,
        limit: int = 100,
    ) -> list[dict]:
        """Get all messages in a session, ordered chronologically.

        Returns both user_message and koan_response entries
        for the given session, sorted by ID (creation order).
        """
        messages: list[dict] = []

        for type_id in (self.USER_MSG, self.KOAN_RESP):
            result = self._em.list_entries(type_id, limit=limit, fields=["*"])
            if not result or not result.get("success"):
                continue
            for item in result.get("items", []):
                data = item.get("data", {}) or {}
                if data.get("session_id") == session_id:
                    messages.append(item)

        # Sort by ID (chronological)
        messages.sort(key=lambda m: m.get("id", 0))
        return messages

    def list_sessions(
        self,
        *,
        limit: int = 20,
        channel: Optional[str] = None,
    ) -> list[SessionInfo]:
        """List recent chat sessions with summary info.

        Scans user_message entries to discover session IDs,
        then builds SessionInfo for each.
        """
        sessions: dict[str, SessionInfo] = {}

        # Scan user messages
        result = self._em.list_entries(self.USER_MSG, limit=1000, fields=["*"])
        if result and result.get("success"):
            for item in result.get("items", []):
                data = item.get("data", {}) or {}
                sid = data.get("session_id", "")
                if not sid:
                    continue
                if channel and data.get("channel") != channel:
                    continue

                info = sessions.get(sid)
                if not info:
                    info = SessionInfo(session_id=sid)
                    sessions[sid] = info

                info.user_count += 1
                info.message_count += 1

                ts = item.get("created_at", "")
                if not info.first_at or ts < info.first_at:
                    info.first_at = ts
                if not info.last_at or ts > info.last_at:
                    info.last_at = ts
                if not info.channel:
                    info.channel = data.get("channel", "")
                if not info.preview:
                    info.preview = (item.get("description", "") or item.get("title", ""))[:80]

        # Count koan responses per session
        result = self._em.list_entries(self.KOAN_RESP, limit=1000, fields=["*"])
        if result and result.get("success"):
            for item in result.get("items", []):
                data = item.get("data", {}) or {}
                sid = data.get("session_id", "")
                if sid in sessions:
                    sessions[sid].koan_count += 1
                    sessions[sid].message_count += 1

        # Sort by last_at descending, apply limit
        sorted_sessions = sorted(
            sessions.values(),
            key=lambda s: s.last_at,
            reverse=True,
        )
        return sorted_sessions[:limit]

    def search_messages(
        self,
        query: str,
        *,
        type_id: Optional[str] = None,
        limit: int = 20,
    ) -> list[dict]:
        """Search messages across sessions using FTS5.

        Args:
            query:   Search text.
            type_id: Restrict to "user_message" or "koan_response".
                     None = search both.
            limit:   Max results.

        Returns:
            List of matching entry dicts.
        """
        results: list[dict] = []
        types = [type_id] if type_id else [self.USER_MSG, self.KOAN_RESP]

        for tid in types:
            search_result = self._em.search_entries(tid, query, limit=limit)
            if search_result and search_result.get("success"):
                for item in search_result.get("items", []):
                    results.append(item)

        # Sort by relevance (search score) then by ID
        results.sort(key=lambda m: m.get("id", 0), reverse=True)
        return results[:limit]

    # ════════════════════════════════════════
    #  Context building
    # ════════════════════════════════════════

    def get_context_for_session(
        self,
        session_id: str,
        *,
        max_chars: int = 24000,
        max_messages: int = 50,
    ) -> str:
        """Build LLM context from a session's history.

        Convenience wrapper around build_chat_context().
        """
        messages = self.get_session_history(session_id)
        return build_chat_context(
            messages,
            max_chars=max_chars,
            max_messages=max_messages,
        )

    # ════════════════════════════════════════
    #  Stats
    # ════════════════════════════════════════

    def stats(self) -> dict[str, Any]:
        """Get chat store statistics."""
        user_count = 0
        koan_count = 0

        result = self._em.list_entries(self.USER_MSG, limit=0)
        if result and result.get("success"):
            user_count = result.get("total", 0)

        result = self._em.list_entries(self.KOAN_RESP, limit=0)
        if result and result.get("success"):
            koan_count = result.get("total", 0)

        return {
            "user_messages": user_count,
            "koan_responses": koan_count,
            "total": user_count + koan_count,
            "sessions": len(self._session_cache),
        }
