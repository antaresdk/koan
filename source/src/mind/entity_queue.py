"""
Entity Queue — Этап D: Thread-safe queue backed by EntityManager.

Replaces the JSON-based Stack (reflections/stack.py) with SQLite-backed
entity lifecycle. Items use entity lifecycle states:

    created    = pending (ready to be popped)
    executing  = in_progress (being worked on)
    done       = completed
    failed     = error
    cancelled  = paused (can be re-queued via retry)

Priority ordering: high > normal > low (FIFO within same priority).
Thread-safe: Lock protects pop() to prevent double-dispatch.

Usage:
    from entity_queue import EntityQueue
    q = EntityQueue(entity_manager, "my_tasks")
    q.add("Fix bug", priority="high", source="user")
    item = q.pop()
    q.complete(item["id"], result="fixed it")
"""
from __future__ import annotations

import threading
import operator
import time
from typing import Any, Optional

from concurrency import ConcurrentModificationError, check_max_concurrent

_PRIORITY_ORDER = {"high": 0, "normal": 1, "low": 2}
_VALID_PRIORITIES = frozenset(_PRIORITY_ORDER)

# Map lifecycle statuses to queue-friendly names
STATUS_PENDING = "created"
STATUS_ACTIVE = "executing"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_PAUSED = "cancelled"


class _OwnedQueueLock:
    """Private nonreentrant queue lock with coherent ownership snapshots.

    Metadata contention may conservatively fail nonblocking acquisition and is
    charged to finite waits. Release may serialize. Cross-thread release is
    supported; a snapshot is a preflight fact, never a replacement for acquire.
    """
    CURRENT = 'current'
    OTHER_OR_FREE = 'other_or_free'
    BUSY = 'busy'

    def __init__(self):
        self._lock = threading.Lock()
        self._metadata = threading.Lock()
        self._owner = None

    def acquire(self, blocking=True, timeout=-1):
        # Native parsing can invoke __index__; complete it outside metadata.
        blocking = bool(blocking)
        probe = threading.Lock()
        timeout = (float.__float__(timeout) if isinstance(timeout, float)
                   else operator.index(timeout))
        probe.acquire(blocking, timeout)  # Native timeout/error/overflow rules.
        probe.release()
        if not blocking or timeout == 0:
            return self._acquire_once()
        deadline = None if timeout == -1 else time.monotonic() + timeout
        return self.acquire_until(deadline)

    def _acquire_once(self):
        if not self._metadata.acquire(False):
            return False
        try:
            if not self._lock.acquire(False):
                return False
            self._owner = threading.get_ident()
            return True
        finally:
            self._metadata.release()

    def acquire_until(self, deadline):
        """Trusted builtin absolute monotonic deadline, including metadata waits."""
        while True:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return False
            acquired = (self._metadata.acquire() if remaining is None
                        else self._metadata.acquire(timeout=remaining))
            if not acquired:
                return False
            try:
                if deadline is not None and time.monotonic() >= deadline:
                    return False
                if self._lock.acquire(False):
                    self._owner = threading.get_ident()
                    return True
            finally:
                self._metadata.release()
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return False
            time.sleep(.001 if remaining is None else min(.001, remaining))

    def release(self):
        with self._metadata:
            self._lock.release()
            self._owner = None

    def locked(self):
        return self._lock.locked()

    def owned_by_current(self):
        state = self.ownership_snapshot()
        if state == self.BUSY:
            raise RuntimeError('Queue ownership metadata unavailable')
        return state == self.CURRENT

    def ownership_snapshot(self):
        if not self._metadata.acquire(False):
            return self.BUSY
        try:
            return self.CURRENT if self._owner == threading.get_ident() else self.OTHER_OR_FREE
        finally:
            self._metadata.release()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *args):
        self.release()


class EntityQueue:
    """Thread-safe priority queue backed by EntityManager.

    Each queue is bound to a single entity type_id.
    Items are entity entries whose lifecycle states drive queue semantics.
    """

    __slots__ = (
        "_em", "_type_id", "_max_completed", "_max_concurrent", "_lock",
    )

    def __init__(
        self,
        entity_manager,
        type_id: str,
        *,
        max_completed: int = 100,
        max_concurrent: int = 0,
        registry=None,
    ):
        """
        Args:
            entity_manager: EntityManager instance (or any object with
                            add_entry/transition/list_by_status/etc.)
            type_id:        Entity type used as the queue storage.
            max_completed:  Auto-prune done/failed beyond this count.
            max_concurrent: Max items in 'executing' status simultaneously.
                            0 = unlimited. Overridden by registry if available.
            registry:       Optional EntityRegistry — overrides max_completed
                            and max_concurrent from QueueConfig if type has
                            queue enabled.
        """
        self._em = entity_manager
        self._type_id = type_id
        self._max_completed = max_completed
        self._max_concurrent = max_concurrent
        self._lock = _OwnedQueueLock()

        # Override from registry if available
        if registry is not None:
            qc = registry.get_queue(type_id)
            if qc and qc.enabled:
                if qc.max_completed > 0:
                    self._max_completed = qc.max_completed
                self._max_concurrent = qc.max_concurrent

    # ════════════════════════════════════════════
    #  Properties
    # ════════════════════════════════════════════

    @property
    def type_id(self) -> str:
        return self._type_id

    @property
    def max_completed(self) -> int:
        return self._max_completed

    @property
    def max_concurrent(self) -> int:
        return self._max_concurrent

    # ════════════════════════════════════════════
    #  Add
    # ════════════════════════════════════════════

    def add(
        self,
        title: str,
        *,
        description: str = "",
        priority: str = "normal",
        source: str = "agent",
        context_ref: str = "",
        status: str = STATUS_PENDING,
        **extra,
    ) -> Optional[dict[str, Any]]:
        """Add a new item to the queue (status=created).

        Args:
            title:       Short task/item title.
            description: Full description for the agent.
            priority:    "high", "normal", or "low".
            source:      Origin: "user", "agent", "reflection", "system", etc.
            context_ref: Optional reference string (e.g. "reflection#42").
            status:      Initial lifecycle status (created/cancelled/etc.).
            **extra:     Additional data fields stored in data dict.

        Returns:
            Entry dict on success, None on failure.
        """
        if priority not in _VALID_PRIORITIES:
            priority = "normal"
        if status not in {
            STATUS_PENDING, STATUS_ACTIVE, STATUS_DONE,
            STATUS_FAILED, STATUS_PAUSED,
        }:
            status = STATUS_PENDING

        data: dict[str, Any] = {
            "priority": priority,
            "source": source,
            "retry_count": 0,
        }
        if context_ref:
            data["context_ref"] = context_ref
        data.update(extra)

        result = self._em.add_entry(
            self._type_id, title, description, data=data,
            status=status,
        )
        if result and result.get("success"):
            return result["entry"]
        return None

    # ════════════════════════════════════════════
    #  Pop / Peek
    # ════════════════════════════════════════════

    def pop(self, *, source: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Take the next pending item (highest priority, FIFO).

        Atomically transitions created → executing.
        Thread-safe: Lock prevents double-dispatch.
        Respects max_concurrent: returns None if limit reached.

        Args:
            source: If given, only pop items from this source.

        Returns:
            Full entry dict, or None if queue is empty or at capacity.
        """
        with self._lock:
            # Check max_concurrent limit before selecting
            if not check_max_concurrent(
                self.active_count(), self._max_concurrent,
            ):
                return None

            items = self._pending_items(source=source)
            if not items:
                return None

            chosen = self._highest_priority(items)

            try:
                result = self._em.transition(
                    self._type_id, chosen["id"], STATUS_ACTIVE,
                )
                if result and result.get("success"):
                    return result["entry"]
            except (ConcurrentModificationError, ValueError):
                # Concurrent modification — item was grabbed by another thread
                pass
            return None

    def peek(self, *, source: Optional[str] = None) -> Optional[dict[str, Any]]:
        """View the next pending item WITHOUT transitioning it.

        Returns:
            Entry dict, or None if nothing pending.
        """
        items = self._pending_items(source=source)
        if not items:
            return None
        return self._highest_priority(items)

    # ════════════════════════════════════════════
    #  Complete / Fail / Cancel / Retry
    # ════════════════════════════════════════════

    def complete(
        self,
        entry_id: int,
        *,
        result: Optional[str] = None,
    ) -> dict[str, Any]:
        """Mark item as done (executing → done).

        Stores result in data.result if provided.
        Auto-prunes old completed items.
        """
        if result is not None:
            self._em.update_entry(
                self._type_id, entry_id, data={"result": result},
            )
        out = self._em.transition(self._type_id, entry_id, STATUS_DONE)
        self._auto_prune()
        return out

    def fail(
        self,
        entry_id: int,
        *,
        error: Optional[str] = None,
    ) -> dict[str, Any]:
        """Mark item as failed (executing → failed).

        Stores error in both entry.error and data.error.
        Auto-prunes old completed items.
        """
        if error:
            self._em.update_entry(
                self._type_id, entry_id, data={"error": error},
            )
        out = self._em.transition(
            self._type_id, entry_id, STATUS_FAILED, error=error,
        )
        self._auto_prune()
        return out

    def cancel(
        self,
        entry_id: int,
        *,
        reason: str = "",
    ) -> dict[str, Any]:
        """Cancel/pause an item (executing → cancelled, or created → cancelled).

        The item can later be re-queued via retry().
        """
        if reason:
            self._em.update_entry(
                self._type_id, entry_id, data={"pause_reason": reason},
            )
        return self._em.transition(
            self._type_id, entry_id, STATUS_PAUSED,
        )

    def retry(self, entry_id: int) -> dict[str, Any]:
        """Re-queue a failed or cancelled item (→ created).

        Increments data.retry_count.
        """
        # Increment retry_count
        entry_result = self._em.get_entry(self._type_id, entry_id)
        if entry_result and entry_result.get("success"):
            entry = entry_result["entry"]
            count = entry.get("data", {}).get("retry_count", 0) + 1
            self._em.update_entry(
                self._type_id, entry_id, data={"retry_count": count},
            )

        return self._em.transition(
            self._type_id, entry_id, STATUS_PENDING,
        )

    # ════════════════════════════════════════════
    #  Query
    # ════════════════════════════════════════════

    def get(self, entry_id: int) -> Optional[dict[str, Any]]:
        """Get a single item by ID."""
        result = self._em.get_entry(self._type_id, entry_id)
        if result and result.get("success"):
            return result["entry"]
        return None

    def list_items(
        self,
        *,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List queue items, optionally filtered by status.

        Args:
            status: Lifecycle status filter (created/executing/done/failed/cancelled).
                    None = all items.
            limit:  Max items to return.
        """
        if status:
            result = self._em.list_by_status(self._type_id, status, limit=limit)
            if result and result.get("success"):
                return result.get("items", [])
            return []
        # All items
        result = self._em.list_entries(
            self._type_id, limit=limit, fields=["*"],
        )
        if result and result.get("success"):
            return result.get("items", [])
        return []

    def pending_count(self) -> int:
        """Number of items ready to be popped (status=created)."""
        counts = self._status_counts()
        return counts.get(STATUS_PENDING, 0)

    def active_count(self) -> int:
        """Number of items currently being executed (status=executing)."""
        counts = self._status_counts()
        return counts.get(STATUS_ACTIVE, 0)

    def summary(self) -> dict[str, int]:
        """Status breakdown: {pending, active, done, failed, paused, total}."""
        counts = self._status_counts()
        return {
            "pending": counts.get(STATUS_PENDING, 0),
            "active": counts.get(STATUS_ACTIVE, 0),
            "done": counts.get(STATUS_DONE, 0),
            "failed": counts.get(STATUS_FAILED, 0),
            "paused": counts.get(STATUS_PAUSED, 0),
            "total": sum(counts.values()),
        }

    def pending_by_source(self, source: str) -> list[dict[str, Any]]:
        """List pending items from a specific source."""
        return self._pending_items(source=source)

    # ════════════════════════════════════════════
    #  Recovery
    # ════════════════════════════════════════════

    def recover_stale(self) -> int:
        """Reset dangling 'executing' items back to 'created'.

        Called at startup to recover items that were in-progress
        when the process was killed. Uses two-step transition:
        executing → cancelled → created (both are valid lifecycle moves).

        Returns count of recovered items.
        """
        result = self._em.list_by_status(
            self._type_id, STATUS_ACTIVE, limit=1000,
        )
        if not result or not result.get("success"):
            return 0

        items = result.get("items", [])
        recovered = 0
        for item in items:
            try:
                # Step 1: executing → cancelled
                r1 = self._em.transition(
                    self._type_id, item["id"], STATUS_PAUSED,
                )
                if not r1 or not r1.get("success"):
                    continue
                # Step 2: cancelled → created
                r2 = self._em.transition(
                    self._type_id, item["id"], STATUS_PENDING,
                )
                if r2 and r2.get("success"):
                    recovered += 1
            except ValueError:
                pass
        return recovered

    # ════════════════════════════════════════════
    #  Internals
    # ════════════════════════════════════════════

    def _pending_items(
        self, *, source: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Get all pending (created) items, optionally filtered by source."""
        result = self._em.list_by_status(
            self._type_id, STATUS_PENDING, limit=1000,
        )
        if not result or not result.get("success"):
            return []

        items = result.get("items", [])
        if source is not None:
            items = [
                i for i in items
                if i.get("data", {}).get("source") == source
            ]
        return items

    @staticmethod
    def _highest_priority(items: list[dict[str, Any]]) -> dict[str, Any]:
        """Select the item with highest priority (FIFO within same level).

        Priority order: high (0) > normal (1) > low (2).
        Within same priority: oldest first (by id, which is auto-increment).
        """
        return min(
            items,
            key=lambda i: (
                _PRIORITY_ORDER.get(
                    i.get("data", {}).get("priority", "normal"), 1,
                ),
                i.get("id", 0),
            ),
        )

    def _status_counts(self) -> dict[str, int]:
        """Get count by status from EntityManager."""
        result = self._em.count_by_status(self._type_id)
        if result and result.get("success"):
            return result.get("counts", {})
        return {}

    def _auto_prune(self) -> int:
        """Remove oldest done/failed items beyond max_completed.

        Returns number of pruned items.
        """
        if self._max_completed <= 0:
            return 0

        pruned = 0
        for status in (STATUS_DONE, STATUS_FAILED):
            result = self._em.list_by_status(
                self._type_id, status, limit=self._max_completed + 500,
            )
            if not result or not result.get("success"):
                continue
            items = result.get("items", [])
            if len(items) <= self._max_completed:
                continue
            # Items are sorted by id ASC — oldest first
            to_remove = items[:-self._max_completed]
            for item in to_remove:
                self._em.remove_entry(self._type_id, item["id"])
                pruned += 1

        return pruned

    def __len__(self) -> int:
        """Total number of items in the queue (all statuses)."""
        s = self.summary()
        return s.get("total", 0)

    def __repr__(self) -> str:
        return f"EntityQueue({self._type_id!r})"
