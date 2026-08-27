"""
ChannelRegistry — M1.3: in-memory registry of runtime channel adapters.

Adapters implement the ``BaseChannelAdapter`` protocol from
``channel_adapter.py`` (or simply expose ``send(OutgoingMessage)``).
The registry keeps the mapping ``channel_key → adapter`` and optionally
``channel_type → adapter`` (for prefix-based lookup).

This is deliberately small. M1 needs only:
    - register
    - unregister
    - resolve by channel_key
    - list

M2 will extend this to support plugin-based adapters with hot reload.
"""
from __future__ import annotations

import threading
from typing import Any, Dict, Iterator, List, Optional


class ChannelRegistry:
    """Thread-safe adapter registry."""

    __slots__ = ("_by_key", "_by_type", "_lock")

    def __init__(self):
        self._by_key: Dict[str, Any] = {}
        self._by_type: Dict[str, Any] = {}
        self._lock = threading.Lock()

    # ────────────────────────────────────────
    #  Registration
    # ────────────────────────────────────────

    def register(
        self,
        channel_key: str,
        adapter: Any,
        *,
        channel_type: str = "",
    ) -> None:
        """Register ``adapter`` for a specific ``channel_key``.

        If ``channel_type`` is provided, the adapter also becomes the
        default for any ``channel_key`` starting with ``channel_type:``.
        """
        if not channel_key:
            raise ValueError("channel_key must be non-empty")
        with self._lock:
            self._by_key[channel_key] = adapter
            if channel_type:
                self._by_type.setdefault(channel_type, adapter)

    def unregister(self, channel_key: str) -> bool:
        """Unregister an adapter. Returns True if something was removed."""
        with self._lock:
            adapter = self._by_key.pop(channel_key, None)
            if adapter is None:
                return False
            # Clean any matching type default (best-effort).
            for t, ad in list(self._by_type.items()):
                if ad is adapter:
                    self._by_type.pop(t, None)
            return True

    # ────────────────────────────────────────
    #  Lookup
    # ────────────────────────────────────────

    def resolve(self, channel_key: str) -> Optional[Any]:
        """Return the adapter for a channel.

        Lookup order:
        1. exact ``channel_key`` match
        2. ``channel_type:*`` prefix → type-default adapter
        """
        if not channel_key:
            return None
        with self._lock:
            direct = self._by_key.get(channel_key)
            if direct is not None:
                return direct
            if ":" in channel_key:
                prefix = channel_key.split(":", 1)[0]
                return self._by_type.get(prefix)
            return None

    def has(self, channel_key: str) -> bool:
        return self.resolve(channel_key) is not None

    def has_exact(self, channel_key: str) -> bool:
        if not channel_key:
            return False
        with self._lock:
            return channel_key in self._by_key

    def list(self) -> List[str]:
        """List all explicitly registered channel keys."""
        with self._lock:
            return sorted(self._by_key.keys())

    def items(self) -> List[tuple]:
        """Snapshot of ``(channel_key, adapter)`` pairs.

        Useful for code that needs to walk every registered adapter
        (e.g. wiring router-history listeners) without poking at
        ``_by_key`` directly.
        """
        with self._lock:
            return list(self._by_key.items())

    def types(self) -> List[str]:
        """List all channel types with a default adapter."""
        with self._lock:
            return sorted(self._by_type.keys())

    # ────────────────────────────────────────
    #  Capabilities (M1.3)
    # ────────────────────────────────────────

    def describe_all(self) -> Dict[str, Dict[str, Any]]:
        """Return ``{channel_key: capabilities_dict}`` for all adapters.

        Adapters that don't implement ``describe_capabilities()`` get
        a conservative default (``can_send=True``, nothing else).
        """
        from .protocol import Capabilities
        out: Dict[str, Dict[str, Any]] = {}
        with self._lock:
            items = list(self._by_key.items())
        for key, adapter in items:
            desc = getattr(adapter, "describe_capabilities", None)
            if callable(desc):
                try:
                    caps = desc()
                    if hasattr(caps, "to_dict"):
                        out[key] = caps.to_dict()
                    elif isinstance(caps, dict):
                        out[key] = dict(caps)
                    else:
                        out[key] = Capabilities().to_dict()
                except Exception as e:
                    out[key] = {"error": str(e), **Capabilities().to_dict()}
            else:
                out[key] = Capabilities().to_dict()
        return out

    def __iter__(self) -> Iterator[str]:
        return iter(self.list())

    def __len__(self) -> int:
        with self._lock:
            return len(self._by_key)
