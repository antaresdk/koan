"""Phase 5 slice 5b — active working set + recent target locality.

Thin layer on top of :mod:`graph_identity` that captures **what the agent
is currently working on** without coupling to dispatcher / gateway / tools.

Two orthogonal pieces of state:

* **Pinned active nodes** — single-pin per kind for ``workspace`` and
  ``repository``. These are explicitly set and explicitly cleared.
* **Recency window** — rolling, bounded queue of recently-touched nodes per
  kind for ``file``, ``process`` and ``terminal_session``. Re-touching a
  node moves it to the front. The window has a fixed capacity; the oldest
  entry is evicted when capacity is exceeded.

The :class:`WorkingSet` does not own its own registry — it holds a
reference to a :class:`GraphIdentityRegistry` and operates on already-
registered :class:`GraphNodeId` instances. Higher slices wire it; this one
just makes the contract testable in isolation.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple

from graph_identity import (
    GraphIdentityError,
    GraphIdentityRegistry,
    GraphNode,
    GraphNodeId,
)


__all__ = [
    "DEFAULT_RECENCY_WINDOW",
    "PINNABLE_KINDS",
    "RECENCY_KINDS",
    "RecentEntry",
    "WorkingSet",
]


PINNABLE_KINDS: frozenset[str] = frozenset({"workspace", "repository"})
RECENCY_KINDS: frozenset[str] = frozenset({"file", "process", "terminal_session"})
DEFAULT_RECENCY_WINDOW = 32


@dataclass(frozen=True)
class RecentEntry:
    """Single entry in a recency queue."""

    node_id: GraphNodeId
    touched_at: float

    def as_row(self) -> Dict[str, Any]:
        return {"id": self.node_id.as_str(), "touched_at": self.touched_at}


class WorkingSet:
    """Pinned active workspace/repo + per-kind recency for file/process/term.

    Construction is intentionally minimal — pass an existing registry; the
    working set never auto-registers nodes itself. Callers must register the
    node first (typically in the same operation that touches it).
    """

    def __init__(
        self,
        registry: GraphIdentityRegistry,
        *,
        window: int = DEFAULT_RECENCY_WINDOW,
        clock: Optional[Any] = None,
    ) -> None:
        if registry is None:
            raise GraphIdentityError("WorkingSet requires a GraphIdentityRegistry")
        if window <= 0:
            raise GraphIdentityError("WorkingSet window must be positive")
        self._registry = registry
        self._window = int(window)
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._pinned: Dict[str, GraphNodeId] = {}
        # ``OrderedDict`` keeps insertion order; we move keys to end on touch
        # so the **last** key is the most recent and the **first** is oldest.
        self._recent: Dict[str, "OrderedDict[GraphNodeId, float]"] = {
            kind: OrderedDict() for kind in RECENCY_KINDS
        }

    # ------------------------------------------------------------------ #
    # Pinned active nodes
    # ------------------------------------------------------------------ #

    def pin(self, node_id: GraphNodeId | str) -> GraphNode:
        """Pin a workspace or repository as the active one for its kind.

        Raises :class:`GraphIdentityError` if the node is not registered, or
        if its kind is not pinnable, or if a different kind is given.
        """
        nid = self._coerce(node_id)
        if nid.kind not in PINNABLE_KINDS:
            raise GraphIdentityError(
                f"kind {nid.kind!r} is not pinnable (allowed: {sorted(PINNABLE_KINDS)})"
            )
        node = self._registry.get(nid)
        if node is None:
            raise GraphIdentityError(f"node {nid.as_str()!r} is not registered")
        with self._lock:
            self._pinned[nid.kind] = nid
        return node

    def unpin(self, kind: str) -> bool:
        if kind not in PINNABLE_KINDS:
            raise GraphIdentityError(
                f"kind {kind!r} is not pinnable (allowed: {sorted(PINNABLE_KINDS)})"
            )
        with self._lock:
            return self._pinned.pop(kind, None) is not None

    def active(self, kind: str) -> Optional[GraphNode]:
        if kind not in PINNABLE_KINDS:
            raise GraphIdentityError(
                f"kind {kind!r} is not pinnable (allowed: {sorted(PINNABLE_KINDS)})"
            )
        with self._lock:
            nid = self._pinned.get(kind)
        if nid is None:
            return None
        # Resolve through the registry so attribute updates are reflected.
        return self._registry.get(nid)

    @property
    def active_workspace(self) -> Optional[GraphNode]:
        return self.active("workspace")

    @property
    def active_repository(self) -> Optional[GraphNode]:
        return self.active("repository")

    # ------------------------------------------------------------------ #
    # Recency window
    # ------------------------------------------------------------------ #

    def touch(self, node_id: GraphNodeId | str) -> RecentEntry:
        """Record a touch on ``node_id``; moves it to the front of its kind queue.

        The node must be registered and its kind must be a recency kind.
        Touching the same node twice updates ``touched_at`` and re-orders.
        """
        nid = self._coerce(node_id)
        if nid.kind not in RECENCY_KINDS:
            raise GraphIdentityError(
                f"kind {nid.kind!r} is not a recency kind (allowed: {sorted(RECENCY_KINDS)})"
            )
        if self._registry.get(nid) is None:
            raise GraphIdentityError(f"node {nid.as_str()!r} is not registered")
        ts = float(self._clock())
        with self._lock:
            queue = self._recent[nid.kind]
            if nid in queue:
                # Move to end (most recent).
                queue.move_to_end(nid)
                queue[nid] = ts
            else:
                queue[nid] = ts
                # Bound the window: drop oldest when over capacity.
                while len(queue) > self._window:
                    queue.popitem(last=False)
        return RecentEntry(node_id=nid, touched_at=ts)

    def recent(self, kind: str, *, limit: Optional[int] = None) -> List[RecentEntry]:
        """Return entries for ``kind`` ordered most-recent-first.

        ``limit`` truncates the result; ``None`` means "all".
        """
        if kind not in RECENCY_KINDS:
            raise GraphIdentityError(
                f"kind {kind!r} is not a recency kind (allowed: {sorted(RECENCY_KINDS)})"
            )
        with self._lock:
            queue = self._recent[kind]
            # Reverse iteration → most recent first.
            entries = [
                RecentEntry(node_id=nid, touched_at=ts)
                for nid, ts in reversed(queue.items())
            ]
        if limit is not None:
            if limit < 0:
                raise GraphIdentityError("limit must be non-negative")
            entries = entries[:limit]
        return entries

    def most_recent(self, kind: str) -> Optional[RecentEntry]:
        items = self.recent(kind, limit=1)
        return items[0] if items else None

    def forget(self, node_id: GraphNodeId | str) -> bool:
        """Remove a node from its recency queue. Returns True if removed."""
        nid = self._coerce(node_id)
        if nid.kind not in RECENCY_KINDS:
            raise GraphIdentityError(
                f"kind {nid.kind!r} is not a recency kind"
            )
        with self._lock:
            queue = self._recent[nid.kind]
            return queue.pop(nid, None) is not None

    def clear_recent(self, kind: Optional[str] = None) -> None:
        """Clear recency for one kind, or all if ``kind`` is ``None``."""
        with self._lock:
            if kind is None:
                for queue in self._recent.values():
                    queue.clear()
                return
            if kind not in RECENCY_KINDS:
                raise GraphIdentityError(
                    f"kind {kind!r} is not a recency kind"
                )
            self._recent[kind].clear()

    def reset(self) -> None:
        """Drop all pinned + recency state."""
        with self._lock:
            self._pinned.clear()
            for queue in self._recent.values():
                queue.clear()

    # ------------------------------------------------------------------ #
    # Snapshots & introspection
    # ------------------------------------------------------------------ #

    @property
    def window(self) -> int:
        return self._window

    def snapshot(self) -> Dict[str, Any]:
        """Return a JSON-serialisable view of the current state."""
        with self._lock:
            return {
                "pinned": {
                    kind: nid.as_str() for kind, nid in self._pinned.items()
                },
                "recent": {
                    kind: [
                        RecentEntry(node_id=nid, touched_at=ts).as_row()
                        for nid, ts in reversed(queue.items())
                    ]
                    for kind, queue in self._recent.items()
                },
                "window": self._window,
            }

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    @staticmethod
    def _coerce(node_id: GraphNodeId | str) -> GraphNodeId:
        if isinstance(node_id, GraphNodeId):
            return node_id
        if isinstance(node_id, str):
            text = node_id.strip()
            if ":" not in text:
                raise GraphIdentityError(f"node id missing kind prefix: {node_id!r}")
            kind, _, digest = text.partition(":")
            if not kind or not digest:
                raise GraphIdentityError(f"malformed node id: {node_id!r}")
            return GraphNodeId(kind=kind, digest=digest)
        raise GraphIdentityError(f"unsupported node id type: {type(node_id).__name__}")
