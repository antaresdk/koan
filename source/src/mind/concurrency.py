"""
Concurrency — Этап F4: max_concurrent enforcement + optimistic locking.

Provides named exception classes and helpers for concurrency control
across the entity system:

1. ConcurrentModificationError — raised by KoanDatabase.transition()
   when optimistic locking detects a race (status changed between
   read and write). Subclasses ValueError for backward compatibility.

2. MaxConcurrentReached — raised or returned when popping from a queue
   would exceed the per-type max_concurrent limit.

3. check_max_concurrent() — guard function for EntityQueue.pop().

Usage:
    from concurrency import ConcurrentModificationError, MaxConcurrentReached

    # In sqlite_store.py transition():
    raise ConcurrentModificationError(entry_id, expected_status, actual_status)

    # In entity_queue.py pop():
    from concurrency import check_max_concurrent
    if not check_max_concurrent(active_count, max_concurrent):
        return None
"""
from __future__ import annotations


class ConcurrentModificationError(ValueError):
    """Raised when optimistic locking detects a concurrent status change.

    The entity's status was modified between the read and the UPDATE.
    Subclasses ValueError so that existing ``except ValueError`` handlers
    continue to work without changes.

    Attributes:
        entry_id:  The entity entry ID involved.
        expected:  Status that was expected (read before UPDATE).
        actual:    Status found after the failed UPDATE.
    """
    __slots__ = ("entry_id", "expected", "actual")

    def __init__(self, entry_id: int, expected: str, actual: str):
        self.entry_id = entry_id
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"Concurrent modification on #{entry_id}: "
            f"expected status '{expected}', got '{actual}'"
        )


class MaxConcurrentReached(Exception):
    """Queue cannot pop: max_concurrent executing items already active.

    Not an error per se — callers should treat this as "queue full,
    try later". Raised only if the caller explicitly wants an exception;
    EntityQueue.pop() returns None instead.

    Attributes:
        type_id:        The entity type whose limit was hit.
        max_concurrent: The configured limit.
        current:        Current number of executing items.
    """
    __slots__ = ("type_id", "max_concurrent", "current")

    def __init__(self, type_id: str, max_concurrent: int, current: int):
        self.type_id = type_id
        self.max_concurrent = max_concurrent
        self.current = current
        super().__init__(
            f"Max concurrent reached for '{type_id}': "
            f"{current}/{max_concurrent} executing"
        )


def check_max_concurrent(active_count: int, max_concurrent: int) -> bool:
    """Return True if another item can be dispatched.

    Args:
        active_count:   Current number of items in 'executing' status.
        max_concurrent: Configured limit. 0 means unlimited.

    Returns:
        True if under the limit (or limit is 0), False otherwise.
    """
    if max_concurrent <= 0:
        return True  # 0 = unlimited
    return active_count < max_concurrent
