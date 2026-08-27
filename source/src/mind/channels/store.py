"""
ChannelStore — M1.2: persistence for channels and channel messages.

Thin wrapper around EntityManager providing high-level operations for
the messenger view: register channels, append messages, fetch feeds,
mark as read, track unread counts.

Architecture
------------
- `channel` entity:         one per chat/room/inbox/feed the user can see.
- `channel_message` entity: one per message inside a channel.

Channels are grouped into categories (`koan`, `people`, `resources`,
`services`, `koans`) so the sidebar can render them in the order
defined in the roadmap (M1.1 — канал Koan первым контактом).

This module is storage-only — runtime adapter logic lives in
`channels.registry.ChannelRegistry` and concrete adapters.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional


# ════════════════════════════════════════════
#  Entity type IDs
# ════════════════════════════════════════════

CHANNEL_TYPE = "channel"
SUBCHANNEL_TYPE = "subchannel"
CHANNEL_MESSAGE_TYPE = "channel_message"

# Default categories rendered by the canonical GUI sidebar (M1.1).
# Order matters — it defines top-to-bottom grouping.
CATEGORIES = ("koan", "people", "resources", "services", "koans")
DEFAULT_CATEGORY = "resources"


# ════════════════════════════════════════════
#  ChannelStore
# ════════════════════════════════════════════

class ChannelStore:
    """Entity-backed store for channels and channel messages.

    Args:
        entity_manager: EntityManager instance providing CRUD.
    """

    __slots__ = ("_em", "_sse_bus", "_message_observers")

    def __init__(self, entity_manager):
        self._em = entity_manager
        self._sse_bus = None
        self._message_observers = []

    def set_sse_bus(self, bus) -> None:
        """Attach an SSE bus for live channel events (M1.5).

        Emitted events (all on channel="system"):
            ``channel.message.new`` — payload: {channel_key, message_id,
                direction, sender, preview, received_at}
            ``channel.updated``     — payload: {channel_key, unread,
                last_message_preview, last_message_at}
        """
        self._sse_bus = bus

    def _emit(self, event: str, data: Dict[str, Any]) -> None:
        bus = self._sse_bus
        if bus is None:
            return
        try:
            bus.emit(event, data=data, channel="system")
        except Exception:
            pass

    def add_message_observer(self, callback) -> bool:
        """Register a best-effort callback for newly persisted messages."""
        if not callable(callback) or callback in self._message_observers:
            return False
        self._message_observers.append(callback)
        return True

    def _notify_message_observers(self, message: Dict[str, Any]) -> None:
        for callback in list(self._message_observers):
            try:
                callback(message)
            except Exception:
                pass

    # ────────────────────────────────────────
    #  Type bootstrapping
    # ────────────────────────────────────────

    def ensure_types(self) -> None:
        """Create the `channel`, `subchannel`, and `channel_message` types if absent.

        Idempotent — safe to call on every startup.
        """
        if not self._em.has_type(CHANNEL_TYPE):
            self._em.create_type(
                CHANNEL_TYPE,
                "Каналы",
                description="Messenger-каналы: Koan, люди, ресурсы, сервисы, другие Koan.",
                icon="💬",
            )
        if not self._em.has_type(SUBCHANNEL_TYPE):
            self._em.create_type(
                SUBCHANNEL_TYPE,
                "Подканалы",
                description="Вложенные каналы внутри channel: папки почты, группы, каналы, DM.",
                icon="🪄",
            )
        if not self._em.has_type(CHANNEL_MESSAGE_TYPE):
            self._em.create_type(
                CHANNEL_MESSAGE_TYPE,
                "Сообщения каналов",
                description="Сообщения внутри messenger-каналов.",
                icon="✉️",
            )

    # ────────────────────────────────────────
    #  Channel CRUD
    # ────────────────────────────────────────

    def register_channel(
        self,
        *,
        channel_key: str,
        title: str,
        category: str = DEFAULT_CATEGORY,
        adapter: str = "",
        icon: str = "",
        description: str = "",
        pinned: bool = False,
        sort_weight: int = 0,
        unread: Optional[int] = None,
        last_message_id: Optional[int] = None,
        last_message_at: Optional[float] = None,
        last_message_preview: Optional[str] = None,
        subchannel_count: Optional[int] = None,
        subchannels_synced_at: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Register (or update) a channel.

        ``channel_key`` is the stable identifier used by adapters
        (``koan:self``, ``email:inbox``, ``matrix:!room:server``, …).
        If a channel with the same ``channel_key`` already exists it is
        updated in place.

        Returns the entity dict under key ``channel``.
        """
        cat = category if category in CATEGORIES else DEFAULT_CATEGORY
        existing = self._find_by_key(channel_key)

        data = {
            "channel_key": channel_key,
            "category": cat,
            "adapter": adapter,
            "icon": icon,
            "pinned": bool(pinned),
            "sort_weight": int(sort_weight),
            "unread": int(unread or 0) if unread is not None else 0,
            "last_message_id": int(last_message_id or 0) if last_message_id is not None else 0,
            "last_message_at": float(last_message_at or 0.0) if last_message_at is not None else 0.0,
            "last_message_preview": str(last_message_preview or "") if last_message_preview is not None else "",
            "subchannel_count": int(subchannel_count or 0) if subchannel_count is not None else 0,
            "subchannels_synced_at": float(subchannels_synced_at or 0.0) if subchannels_synced_at is not None else 0.0,
            "metadata": dict(metadata or {}),
        }

        if existing:
            # Preserve runtime counters that the caller did not pass.
            prev = existing.get("data", {}) or {}
            if unread is None and "unread" in prev:
                data["unread"] = prev["unread"]
            if last_message_id is None and "last_message_id" in prev:
                data["last_message_id"] = prev["last_message_id"]
            if last_message_at is None and "last_message_at" in prev:
                data["last_message_at"] = prev["last_message_at"]
            if last_message_preview is None and "last_message_preview" in prev:
                data["last_message_preview"] = prev["last_message_preview"]
            if subchannel_count is None and "subchannel_count" in prev:
                data["subchannel_count"] = prev["subchannel_count"]
            if subchannels_synced_at is None and "subchannels_synced_at" in prev:
                data["subchannels_synced_at"] = prev["subchannels_synced_at"]
            if "cursor" in prev:
                data["cursor"] = prev["cursor"]
            result = self._em.update_entry(
                CHANNEL_TYPE, existing["id"],
                title=title, description=description, data=data,
            )
            if result.get("success"):
                return {"success": True, "channel": result.get("entry", existing)}
            return result

        result = self._em.add_entry(
            CHANNEL_TYPE, title=title, description=description, data=data,
        )
        if result.get("success"):
            return {"success": True, "channel": result.get("entry")}
        return result

    def get_channel(self, channel_key: str) -> Optional[Dict[str, Any]]:
        """Get a channel entity by its stable key, or ``None``."""
        return self._find_by_key(channel_key)

    def list_channels(
        self,
        *,
        category: str = "",
        limit: int = 0,
    ) -> List[Dict[str, Any]]:
        """List channels, sorted by (category order, pinned, sort_weight, last_message_at).

        The Koan channel (category ``koan``) is always first when present —
        this matches the M1.1 UI requirement.
        """
        result = self._em.list_entries(
            CHANNEL_TYPE, limit=limit or 0, fields=["*"],
        )
        if not result or not result.get("success"):
            return []
        items = result.get("items", []) or []

        if category:
            items = [
                it for it in items
                if (it.get("data", {}) or {}).get("category") == category
            ]

        cat_order = {c: i for i, c in enumerate(CATEGORIES)}

        def _key(item: Dict[str, Any]):
            data = item.get("data", {}) or {}
            cat = data.get("category", DEFAULT_CATEGORY)
            return (
                cat_order.get(cat, 99),
                0 if data.get("pinned") else 1,
                -int(data.get("sort_weight", 0)),
                -float(data.get("last_message_at", 0.0) or 0.0),
                -int(item.get("id", 0)),
            )

        items.sort(key=_key)
        return items

    def delete_channel(self, channel_key: str) -> Dict[str, Any]:
        """Delete a channel and all its messages."""
        ch = self._find_by_key(channel_key)
        if not ch:
            return {"success": False, "error": f"channel '{channel_key}' not found"}
        # Remove nested subchannels and their messages first.
        subs = self.list_subchannels(parent_channel_key=channel_key)
        for sub in subs:
            sub_key = ((sub.get("data", {}) or {}).get("channel_key") or "").strip()
            if sub_key:
                self.delete_subchannel(sub_key)
        # Remove messages first.
        msgs = self._list_messages_raw(channel_key)
        for m in msgs:
            self._em.remove_entry(CHANNEL_MESSAGE_TYPE, m["id"])
        return self._em.remove_entry(CHANNEL_TYPE, ch["id"])

    def register_subchannel(
        self,
        *,
        parent_channel_key: str,
        channel_key: str,
        title: str,
        adapter: str = "",
        icon: str = "",
        description: str = "",
        kind: str = "",
        is_admin: bool = False,
        is_readonly: bool = False,
        pinned: bool = False,
        sort_weight: int = 0,
        unread: Optional[int] = None,
        last_message_at: Optional[float] = None,
        last_message_preview: Optional[str] = None,
        capabilities: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Register (or update) a nested subchannel under a root channel."""
        parent = self._find_by_key(parent_channel_key)
        if not parent:
            return {"success": False, "error": f"parent channel '{parent_channel_key}' not found"}

        existing = self._find_subchannel(channel_key)
        data = {
            "channel_key": channel_key,
            "parent_channel_id": int(parent.get("id", 0) or 0),
            "parent_channel_key": parent_channel_key,
            "category": ((parent.get("data", {}) or {}).get("category") or DEFAULT_CATEGORY),
            "adapter": adapter or ((parent.get("data", {}) or {}).get("adapter") or ""),
            "icon": icon,
            "kind": kind,
            "is_admin": bool(is_admin),
            "is_readonly": bool(is_readonly),
            "pinned": bool(pinned),
            "sort_weight": int(sort_weight),
            "unread": int(unread or 0) if unread is not None else 0,
            "last_message_id": 0,
            "last_message_at": float(last_message_at or 0.0) if last_message_at is not None else 0.0,
            "last_message_preview": str(last_message_preview or "") if last_message_preview is not None else "",
            "capabilities": dict(capabilities or {}),
            "metadata": dict(metadata or {}),
        }

        if existing:
            prev = existing.get("data", {}) or {}
            for key in ("last_message_id", "cursor"):
                if key in prev:
                    data[key] = prev[key]
            if unread is None and "unread" in prev:
                data["unread"] = prev["unread"]
            if last_message_at is None and "last_message_at" in prev:
                data["last_message_at"] = prev["last_message_at"]
            if last_message_preview is None and "last_message_preview" in prev:
                data["last_message_preview"] = prev["last_message_preview"]
            result = self._em.update_entry(
                SUBCHANNEL_TYPE, existing["id"],
                title=title, description=description, data=data,
            )
            if result.get("success"):
                self._touch_parent_subchannel_count(parent)
                return {"success": True, "subchannel": result.get("entry", existing)}
            return result

        result = self._em.add_entry(
            SUBCHANNEL_TYPE, title=title, description=description, data=data,
        )
        if result.get("success"):
            self._touch_parent_subchannel_count(parent)
            return {"success": True, "subchannel": result.get("entry")}
        return result

    def get_subchannel(self, channel_key: str) -> Optional[Dict[str, Any]]:
        """Get a subchannel entity by its stable key, or ``None``."""
        return self._find_subchannel(channel_key)

    def list_subchannels(
        self,
        *,
        parent_channel_key: str = "",
        limit: int = 0,
    ) -> List[Dict[str, Any]]:
        """List subchannels, optionally filtered by parent root channel."""
        result = self._em.list_entries(
            SUBCHANNEL_TYPE, limit=0, fields=["*"],
        )
        if not result or not result.get("success"):
            return []
        items = result.get("items", []) or []
        if parent_channel_key:
            items = [
                it for it in items
                if ((it.get("data", {}) or {}).get("parent_channel_key") or "") == parent_channel_key
            ]

        def _key(item: Dict[str, Any]):
            data = item.get("data", {}) or {}
            return (
                0 if data.get("pinned") else 1,
                -int(data.get("sort_weight", 0)),
                -float(data.get("last_message_at", 0.0) or 0.0),
                -int(item.get("id", 0)),
            )

        items.sort(key=_key)
        if limit and limit > 0:
            return items[:limit]
        return items

    def delete_subchannel(self, channel_key: str) -> Dict[str, Any]:
        """Delete a subchannel and its messages."""
        sub = self._find_subchannel(channel_key)
        if not sub:
            return {"success": False, "error": f"subchannel '{channel_key}' not found"}
        msgs = self._list_messages_raw(channel_key)
        for m in msgs:
            self._em.remove_entry(CHANNEL_MESSAGE_TYPE, m["id"])
        parent = self._find_by_key(((sub.get("data", {}) or {}).get("parent_channel_key") or ""))
        result = self._em.remove_entry(SUBCHANNEL_TYPE, sub["id"])
        if result.get("success") and parent:
            self._touch_parent_subchannel_count(parent)
        return result

    # ────────────────────────────────────────
    #  Messages
    # ────────────────────────────────────────

    def append_message(
        self,
        *,
        channel_key: str,
        text: str,
        sender: str = "",
        direction: str = "in",
        external_id: str = "",
        attachments: Optional[List[Dict[str, Any]]] = None,
        reply_to: str = "",
        received_at: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
        mark_unread: bool = True,
    ) -> Dict[str, Any]:
        """Append a message to a channel.

        ``direction``:
            ``"in"``  — incoming from the channel (counts towards unread).
            ``"out"`` — outgoing (sent by user or Koan).
            ``"sys"`` — system note (does not affect unread).

        Idempotency: if ``external_id`` is non-empty and a message with the
        same ``(channel_key, external_id)`` pair exists, it is returned
        unchanged instead of being inserted twice.
        """
        channel = self._find_container(channel_key)
        if not channel:
            return {"success": False, "error": f"channel '{channel_key}' not found"}

        if external_id:
            existing = self._find_message_by_external_id(channel_key, external_id)
            if existing:
                return {"success": True, "message": existing, "duplicate": True}

        ts = float(received_at) if received_at is not None else time.time()
        data = {
            "channel_key": channel_key,
            "channel_id": channel["id"],
            "direction": direction,
            "sender": sender,
            "external_id": external_id,
            "received_at": ts,
            "attachments": list(attachments or []),
            "reply_to": reply_to,
            "metadata": dict(metadata or {}),
            "read": False if (direction == "in" and mark_unread) else True,
        }

        title = (text or "").strip().splitlines()[0] if text else ""
        title = title[:120] or "(empty)"

        result = self._em.add_entry(
            CHANNEL_MESSAGE_TYPE,
            title=title,
            description=text or "",
            data=data,
        )
        if not result.get("success"):
            return result

        message = result["entry"]

        # Touch parent channel counters.
        ch_data = dict(channel.get("data", {}) or {})
        ch_data["last_message_id"] = message["id"]
        ch_data["last_message_at"] = ts
        ch_data["last_message_preview"] = (text or "")[:200]
        if direction == "in" and mark_unread:
            ch_data["unread"] = int(ch_data.get("unread", 0)) + 1
        self._update_container(channel, ch_data)

        self._emit("channel.message.new", {
            "channel_key": channel_key,
            "message_id": message["id"],
            "direction": direction,
            "sender": sender,
            "preview": ch_data.get("last_message_preview", ""),
            "received_at": ts,
        })
        self._emit("channel.updated", {
            "channel_key": channel_key,
            "unread": int(ch_data.get("unread", 0)),
            "last_message_preview": ch_data.get("last_message_preview", ""),
            "last_message_at": ts,
        })

        self._notify_message_observers(message)

        return {"success": True, "message": message}

    def upsert_message(
        self,
        *,
        channel_key: str,
        text: str,
        sender: str = "",
        direction: str = "in",
        external_id: str = "",
        attachments: Optional[List[Dict[str, Any]]] = None,
        reply_to: str = "",
        received_at: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
        mark_unread: bool = True,
    ) -> Dict[str, Any]:
        """Append or update a message by ``(channel_key, external_id)``.

        This is used by projection code for status rows such as
        ``draft -> sent -> verified`` where the user should see one timeline
        item evolve instead of several duplicate messages.
        """
        if not external_id:
            return self.append_message(
                channel_key=channel_key,
                text=text,
                sender=sender,
                direction=direction,
                external_id=external_id,
                attachments=attachments,
                reply_to=reply_to,
                received_at=received_at,
                metadata=metadata,
                mark_unread=mark_unread,
            )

        channel = self._find_container(channel_key)
        if not channel:
            return {"success": False, "error": f"channel '{channel_key}' not found"}

        existing = self._find_message_by_external_id(channel_key, external_id)
        if not existing:
            return self.append_message(
                channel_key=channel_key,
                text=text,
                sender=sender,
                direction=direction,
                external_id=external_id,
                attachments=attachments,
                reply_to=reply_to,
                received_at=received_at,
                metadata=metadata,
                mark_unread=mark_unread,
            )

        ts = float(received_at) if received_at is not None else time.time()
        old_data = dict(existing.get("data", {}) or {})
        old_metadata = dict(old_data.get("metadata", {}) or {})
        new_metadata = {**old_metadata, **dict(metadata or {})}
        new_data = {
            **old_data,
            "channel_key": channel_key,
            "channel_id": channel["id"],
            "direction": direction,
            "sender": sender,
            "external_id": external_id,
            "received_at": float(old_data.get("received_at", 0) or ts),
            "attachments": list(attachments or old_data.get("attachments") or []),
            "reply_to": reply_to or old_data.get("reply_to", ""),
            "metadata": new_metadata,
            "read": bool(old_data.get("read", True)) if direction == "in" else True,
        }
        title = (text or "").strip().splitlines()[0] if text else ""
        title = title[:120] or existing.get("title") or "(empty)"
        result = self._em.update_entry(
            CHANNEL_MESSAGE_TYPE,
            int(existing["id"]),
            title=title,
            description=text or existing.get("description", ""),
            data=new_data,
        )
        if isinstance(result, dict) and result.get("success") is False:
            return result
        message = (result or {}).get("entry") if isinstance(result, dict) else result
        if not isinstance(message, dict):
            message = {**existing, "title": title, "description": text or existing.get("description", ""), "data": new_data}

        ch_data = dict(channel.get("data", {}) or {})
        ch_data["last_message_id"] = message.get("id", existing.get("id"))
        ch_data["last_message_at"] = ts
        ch_data["last_message_preview"] = (text or existing.get("description", ""))[:200]
        self._update_container(channel, ch_data)

        self._emit("channel.message.updated", {
            "channel_key": channel_key,
            "message_id": message.get("id", existing.get("id")),
            "direction": direction,
            "sender": sender,
            "preview": ch_data.get("last_message_preview", ""),
            "received_at": ts,
        })
        self._emit("channel.updated", {
            "channel_key": channel_key,
            "unread": int(ch_data.get("unread", 0)),
            "last_message_preview": ch_data.get("last_message_preview", ""),
            "last_message_at": ts,
        })
        return {"success": True, "message": message, "updated": True}

    def update_message_metadata(
        self,
        *,
        channel_key: str,
        message_id: int | str = 0,
        external_id: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Merge metadata into an existing channel message."""
        target = None
        target_id = str(message_id or "").strip()
        target_external = str(external_id or "").strip()
        for item in self._list_messages_raw(channel_key):
            data = item.get("data", {}) or {}
            if target_id and str(item.get("id") or "") == target_id:
                target = item
                break
            if target_external and str(data.get("external_id") or "") == target_external:
                target = item
                break
        if not target:
            return {"success": False, "error": "message not found"}

        data = dict(target.get("data", {}) or {})
        data["metadata"] = {**dict(data.get("metadata", {}) or {}), **dict(metadata or {})}
        result = self._em.update_entry(
            CHANNEL_MESSAGE_TYPE,
            int(target["id"]),
            data=data,
        )
        if isinstance(result, dict) and result.get("success") is False:
            return result
        message = (result or {}).get("entry") if isinstance(result, dict) else result
        if not isinstance(message, dict):
            message = {**target, "data": data}

        self._emit("channel.message.updated", {
            "channel_key": channel_key,
            "message_id": message.get("id", target.get("id")),
            "direction": data.get("direction", "in"),
            "sender": data.get("sender", ""),
            "preview": (target.get("description") or target.get("title") or "")[:200],
            "received_at": float(data.get("received_at", 0) or time.time()),
        })
        return {"success": True, "message": message, "updated": True}

    def list_messages(
        self,
        channel_key: str,
        *,
        limit: int = 50,
        before_id: int = 0,
    ) -> List[Dict[str, Any]]:
        """Return the most recent ``limit`` messages of a channel.

        Messages are returned in chronological order (oldest first) so the
        GUI can append them directly to a chat view. If ``before_id`` is
        provided, only messages with ``id < before_id`` are returned
        (used for pagination).
        """
        items = self._list_messages_raw(channel_key)
        if before_id:
            items = [it for it in items if int(it.get("id", 0)) < int(before_id)]
        # newest first from storage → take last N → re-sort chronologically.
        items.sort(key=lambda m: int(m.get("id", 0)), reverse=True)
        slice_ = items[: max(1, int(limit))]
        slice_.sort(key=lambda m: int(m.get("id", 0)))
        return slice_

    def mark_read(self, channel_key: str) -> Dict[str, Any]:
        """Mark all messages in a channel as read, reset unread counter."""
        channel = self._find_container(channel_key)
        if not channel:
            return {"success": False, "error": f"channel '{channel_key}' not found"}

        items = self._list_messages_raw(channel_key)
        touched = 0
        for msg in items:
            data = msg.get("data", {}) or {}
            if data.get("read"):
                continue
            new_data = dict(data)
            new_data["read"] = True
            self._em.update_entry(CHANNEL_MESSAGE_TYPE, msg["id"], data=new_data)
            touched += 1

        ch_data = dict(channel.get("data", {}) or {})
        ch_data["unread"] = 0
        self._update_container(channel, ch_data)

        self._emit("channel.updated", {
            "channel_key": channel_key,
            "unread": 0,
            "last_message_preview": ch_data.get("last_message_preview", ""),
            "last_message_at": float(ch_data.get("last_message_at", 0) or 0),
        })

        return {"success": True, "updated": touched}

    def unread_count(self, channel_key: str) -> int:
        """Return the cached unread counter for a channel (0 if unknown)."""
        ch = self._find_container(channel_key)
        if not ch:
            return 0
        return int((ch.get("data", {}) or {}).get("unread", 0))

    # ──────────────────────────────────────
    #  Cursor (M1.7 — channel_sync resume state)
    # ──────────────────────────────────────

    def get_cursor(self, channel_key: str) -> str:
        """Opaque per-channel cursor used by adapters to resume ``fetch_events``.

        Returns empty string if the channel is unknown or has no saved cursor.
        """
        ch = self._find_container(channel_key)
        if not ch:
            return ""
        return str((ch.get("data", {}) or {}).get("cursor", "") or "")

    def set_cursor(self, channel_key: str, cursor: str) -> bool:
        """Persist the latest ``next_cursor`` returned by an adapter.

        Returns ``True`` on success, ``False`` if the channel is unknown
        or the cursor is unchanged (no-op).
        """
        ch = self._find_container(channel_key)
        if not ch:
            return False
        data = dict(ch.get("data", {}) or {})
        if str(data.get("cursor", "") or "") == str(cursor or ""):
            return False
        data["cursor"] = str(cursor or "")
        self._update_container(ch, data)
        return True

    # ────────────────────────────────────────
    #  Internals
    # ────────────────────────────────────────

    def _find_by_key(self, channel_key: str) -> Optional[Dict[str, Any]]:
        if not channel_key:
            return None
        result = self._em.list_entries(CHANNEL_TYPE, limit=0, fields=["*"])
        if not result or not result.get("success"):
            return None
        for item in result.get("items", []) or []:
            data = item.get("data", {}) or {}
            if data.get("channel_key") == channel_key:
                return item
        return None

    def _find_subchannel(self, channel_key: str) -> Optional[Dict[str, Any]]:
        if not channel_key:
            return None
        result = self._em.list_entries(SUBCHANNEL_TYPE, limit=0, fields=["*"])
        if not result or not result.get("success"):
            return None
        for item in result.get("items", []) or []:
            data = item.get("data", {}) or {}
            if data.get("channel_key") == channel_key:
                return item
        return None

    def _find_container(self, channel_key: str) -> Optional[Dict[str, Any]]:
        return self._find_by_key(channel_key) or self._find_subchannel(channel_key)

    def _update_container(self, item: Dict[str, Any], data: Dict[str, Any]) -> None:
        type_id = item.get("type_id") or CHANNEL_TYPE
        self._em.update_entry(type_id, item["id"], data=data)

    def _touch_parent_subchannel_count(self, parent: Dict[str, Any]) -> None:
        parent_key = ((parent.get("data", {}) or {}).get("channel_key") or "").strip()
        if not parent_key:
            return
        data = dict(parent.get("data", {}) or {})
        data["subchannel_count"] = len(self.list_subchannels(parent_channel_key=parent_key))
        data["subchannels_synced_at"] = time.time()
        self._em.update_entry(CHANNEL_TYPE, parent["id"], data=data)

    def _list_messages_raw(self, channel_key: str) -> List[Dict[str, Any]]:
        result = self._em.list_entries(
            CHANNEL_MESSAGE_TYPE, limit=0, fields=["*"],
        )
        if not result or not result.get("success"):
            return []
        return [
            it for it in (result.get("items", []) or [])
            if (it.get("data", {}) or {}).get("channel_key") == channel_key
        ]

    def _find_message_by_external_id(
        self, channel_key: str, external_id: str,
    ) -> Optional[Dict[str, Any]]:
        if not external_id:
            return None
        for it in self._list_messages_raw(channel_key):
            data = it.get("data", {}) or {}
            if data.get("external_id") == external_id:
                return it
        return None
