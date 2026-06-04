"""
ChannelAdapter Protocol — M1.3.

Extended capabilities contract for messenger adapters. Designed as a
**pure additive layer** on top of ``channel_adapter.BaseChannelAdapter``:

* Existing ``GUIChannelAdapter`` / ``TelegramChannelAdapter`` keep working
  unchanged — they simply do not advertise the new capabilities.
* New adapters (Email, RSS, Matrix, Generic Web) inherit
  :class:`ChannelAdapterMixin` to get sane defaults and override only the
  methods they actually need.

The 6 protocol methods (from KOAN_AS_MESSENGER.md + ROADMAP_DETAILED.md
M1.3) are optional. The ``ChannelRegistry.describe_all()`` helper
surfaces what each registered adapter can do so the UI can render
appropriate controls.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


# ════════════════════════════════════════════
#  Value objects
# ════════════════════════════════════════════

@dataclass(slots=True)
class Capabilities:
    """What an adapter can do. Returned by ``describe_capabilities()``."""

    #: Can incoming events be fetched (polling/stream)?
    can_fetch: bool = False
    #: Can outgoing messages be sent?
    can_send: bool = True
    #: Can the adapter list nested channels (folders, rooms, sub-feeds)?
    can_list_sub_channels: bool = False
    #: Does it require explicit authentication?
    needs_auth: bool = False
    #: Supports attachments on outgoing messages.
    attachments: bool = False
    #: Supports emoji reactions.
    reactions: bool = False
    #: Supports reply threads (reply_to references).
    threads: bool = False
    #: Supports mark-as-read / unread tracking.
    read_markers: bool = True
    #: Free-form map for adapter-specific feature flags.
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "can_fetch": self.can_fetch,
            "can_send": self.can_send,
            "can_list_sub_channels": self.can_list_sub_channels,
            "needs_auth": self.needs_auth,
            "attachments": self.attachments,
            "reactions": self.reactions,
            "threads": self.threads,
            "read_markers": self.read_markers,
            "extra": dict(self.extra),
        }


@dataclass(slots=True)
class SubChannel:
    """A nested channel inside an adapter (Email folder, Matrix room…)."""

    key: str
    title: str
    unread: int = 0
    icon: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "unread": self.unread,
            "icon": self.icon,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class AuthState:
    """Outcome of an ``authenticate()`` call."""

    authenticated: bool = False
    reason: str = ""
    expires_at: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "authenticated": self.authenticated,
            "reason": self.reason,
            "expires_at": self.expires_at,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class FetchedEvents:
    """Events returned by ``fetch_events()``.

    ``events`` items are free-form dicts; ``IncomingMessage``-compatible
    payloads are recommended. ``next_cursor`` is opaque state the adapter
    uses to resume on the next call.

    ``typing_users`` — per-room list of users currently typing.
    ``read_receipts`` — per-room read receipts ``{room_id: {event_id: [user_ids]}``.
    """

    events: List[Dict[str, Any]] = field(default_factory=list)
    next_cursor: str = ""
    has_more: bool = False
    typing_users: Dict[str, List[str]] = field(default_factory=dict)
    read_receipts: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "events": list(self.events),
            "next_cursor": self.next_cursor,
            "has_more": self.has_more,
        }
        if self.typing_users:
            d["typing_users"] = dict(self.typing_users)
        if self.read_receipts:
            d["read_receipts"] = dict(self.read_receipts)
        return d


@dataclass(slots=True)
class ExecuteResult:
    """Outcome of an ``execute()`` command."""

    success: bool = False
    result: Any = None
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "result": self.result,
            "error": self.error,
        }


# ════════════════════════════════════════════
#  Protocol
# ════════════════════════════════════════════

@runtime_checkable
class ChannelAdapterProtocol(Protocol):
    """Extended capabilities contract (M1.3).

    All methods are optional: the default implementation lives in
    :class:`ChannelAdapterMixin`. Adapters that don't implement a method
    should return a "no-op" result advertising the missing capability.
    """

    channel_type: str

    def describe_capabilities(self) -> Capabilities: ...

    def list_sub_channels(self) -> List[SubChannel]: ...

    def authenticate(self, credentials: Dict[str, Any]) -> AuthState: ...

    def refresh_auth(self) -> AuthState: ...

    def fetch_events(
        self, *, cursor: str = "", limit: int = 50,
    ) -> FetchedEvents: ...

    def execute(
        self, command: str, args: Optional[Dict[str, Any]] = None,
    ) -> ExecuteResult: ...


# ════════════════════════════════════════════
#  Mixin with defaults
# ════════════════════════════════════════════

class ChannelAdapterMixin:
    """Drop-in defaults for the 6 protocol methods.

    Concrete adapters typically override only ``describe_capabilities``
    plus whichever methods they actually support. The defaults are
    intentionally conservative: they advertise no capabilities and
    return empty results rather than raising, so the UI can gracefully
    degrade.
    """

    # ``channel_type`` is supplied either by ``BaseChannelAdapter`` or
    # by the concrete adapter.
    channel_type: str = ""

    def describe_capabilities(self) -> Capabilities:
        return Capabilities()

    def list_sub_channels(self) -> List[SubChannel]:
        return []

    def authenticate(self, credentials: Dict[str, Any]) -> AuthState:
        return AuthState(
            authenticated=False,
            reason="authenticate() not implemented",
        )

    def refresh_auth(self) -> AuthState:
        return AuthState(
            authenticated=False,
            reason="refresh_auth() not implemented",
        )

    def fetch_events(
        self, *, cursor: str = "", limit: int = 50,
    ) -> FetchedEvents:
        return FetchedEvents()

    def execute(
        self, command: str, args: Optional[Dict[str, Any]] = None,
    ) -> ExecuteResult:
        return ExecuteResult(
            success=False,
            error=f"execute({command!r}) not implemented",
        )
