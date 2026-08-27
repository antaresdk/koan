"""
Entity Lifecycle — unified state machine for all active entity types.

Provides a clean API for lifecycle transitions, wrapping EntityManager's
low-level transition() with validation, convenience methods, and
integration with LifecycleManager heartbeat.

State machine:
    created   → executing, cancelled
    executing → done, failed, cancelled
    failed    → created (retry)
    cancelled → created (restart)
    done      → (terminal)

Usage:
    from entity_lifecycle import EntityLifecycle

    lifecycle = EntityLifecycle(entity_manager, registry, lifecycle_manager)

    # Start execution
    lifecycle.start(entity_id)          # created → executing

    # Complete
    lifecycle.complete(entity_id)       # executing → done

    # Fail with error
    lifecycle.fail(entity_id, "timeout")  # executing → failed

    # Cancel
    lifecycle.cancel(entity_id)         # executing → cancelled

    # Retry failed
    lifecycle.retry(entity_id)          # failed → created

    # Heartbeat
    lifecycle.heartbeat(entity_id)      # updates last_heartbeat timestamp
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional


# ═══════════════════════════════════════════════════════════════════════
#  Transition Table
# ═══════════════════════════════════════════════════════════════════════

TRANSITIONS: Dict[str, tuple[str, ...]] = {
    "created":   ("executing", "cancelled"),
    "executing": ("done", "failed", "cancelled"),
    "failed":    ("created",),
    "cancelled": ("created",),
    "done":      (),         # terminal
}

TERMINAL_STATUSES = frozenset({"done"})
ACTIVE_STATUSES = frozenset({"created", "executing"})
FINAL_STATUSES = frozenset({"done", "failed", "cancelled"})


class InvalidTransition(ValueError):
    """Raised when a lifecycle transition is not valid."""

    def __init__(self, entity_id: int, old_status: str, new_status: str):
        valid = TRANSITIONS.get(old_status, ())
        super().__init__(
            f"Entity #{entity_id}: {old_status} → {new_status} is invalid "
            f"(valid transitions: {', '.join(valid) or 'none'})"
        )
        self.entity_id = entity_id
        self.old_status = old_status
        self.new_status = new_status


# ═══════════════════════════════════════════════════════════════════════
#  EntityLifecycle
# ═══════════════════════════════════════════════════════════════════════

class EntityLifecycle:
    """Unified state machine for all active entity types.

    Wraps EntityManager.transition() with:
    - Validation against TRANSITIONS table
    - Convenience methods (start, complete, fail, cancel, retry)
    - Heartbeat delegation to LifecycleManager
    - Entity metadata updates (started_at, completed_at, error)
    - Type-aware: uses EntityRegistry to find type_id from entity

    Thread-safety: relies on EntityManager's optimistic locking.
    """

    __slots__ = ("_em", "_registry", "_lm")

    def __init__(self, entity_manager, registry, lifecycle_manager=None):
        """
        Args:
            entity_manager:    EntityManager with transition() and get_entry().
            registry:          EntityRegistry for type lookup.
            lifecycle_manager: Optional LifecycleManager for heartbeat.
        """
        self._em = entity_manager
        self._registry = registry
        self._lm = lifecycle_manager

    # ════════════════════════════════════════════
    #  Core transition
    # ════════════════════════════════════════════

    def transition(self, type_id: str, entity_id: int,
                   new_status: str, *, error: str = "") -> Dict[str, Any]:
        """Execute a lifecycle transition with validation.

        Args:
            type_id:     Entity type (e.g. "reflections", "tasks").
            entity_id:   Entry ID.
            new_status:  Target status.
            error:       Error message (for failed transitions).

        Returns:
            EntityManager.transition() result dict.

        Raises:
            InvalidTransition: if the transition is not valid.
        """
        result = self._em.transition(
            type_id, entity_id, new_status,
            error=error if error else None,
        )
        if not result.get("success"):
            err_msg = result.get("error", "unknown")
            # If EntityManager reports invalid transition, wrap it
            if "→" in err_msg or "transition" in err_msg.lower():
                raise InvalidTransition(entity_id, "", new_status)
            raise ValueError(f"Transition failed for {type_id}#{entity_id}: {err_msg}")
        return result

    # ════════════════════════════════════════════
    #  Convenience methods
    # ════════════════════════════════════════════

    def start(self, type_id: str, entity_id: int) -> Dict[str, Any]:
        """Start execution: created → executing."""
        return self.transition(type_id, entity_id, "executing")

    def complete(self, type_id: str, entity_id: int) -> Dict[str, Any]:
        """Mark as done: executing → done."""
        return self.transition(type_id, entity_id, "done")

    def fail(self, type_id: str, entity_id: int,
             error: str = "Unknown error") -> Dict[str, Any]:
        """Mark as failed: executing → failed."""
        return self.transition(type_id, entity_id, "failed", error=error)

    def cancel(self, type_id: str, entity_id: int) -> Dict[str, Any]:
        """Cancel: executing|created → cancelled."""
        return self.transition(type_id, entity_id, "cancelled")

    def retry(self, type_id: str, entity_id: int) -> Dict[str, Any]:
        """Retry: failed|cancelled → created."""
        return self.transition(type_id, entity_id, "created")

    # ════════════════════════════════════════════
    #  Heartbeat
    # ════════════════════════════════════════════

    def heartbeat(self, type_id: str, entity_id: int) -> None:
        """Update heartbeat timestamp for an executing entity.

        Delegates to LifecycleManager if available, otherwise
        directly updates entity data.
        """
        if self._lm:
            self._lm.heartbeat(type_id, entity_id)
        else:
            now = time.strftime("%Y-%m-%d %H:%M:%S")
            self._em.update_entry(
                type_id, entity_id,
                data={"last_heartbeat": now},
            )

    # ════════════════════════════════════════════
    #  Queries
    # ════════════════════════════════════════════

    def get_status(self, type_id: str, entity_id: int) -> str:
        """Get current status of an entity."""
        result = self._em.get_entry(type_id, entity_id)
        if not result or not result.get("success"):
            return "unknown"
        return result.get("entry", {}).get("status", "done")

    def is_active(self, type_id: str, entity_id: int) -> bool:
        """Check if entity is in an active (non-terminal) status."""
        return self.get_status(type_id, entity_id) in ACTIVE_STATUSES

    def is_terminal(self, type_id: str, entity_id: int) -> bool:
        """Check if entity is in a terminal status."""
        return self.get_status(type_id, entity_id) in FINAL_STATUSES

    def pending_count(self, type_id: str) -> int:
        """Count entities in 'created' status (waiting to execute)."""
        result = self._em.count_by_status(type_id)
        if not result or not result.get("success"):
            return 0
        return result.get("counts", {}).get("created", 0)

    def executing_count(self, type_id: str) -> int:
        """Count entities currently executing."""
        result = self._em.count_by_status(type_id)
        if not result or not result.get("success"):
            return 0
        return result.get("counts", {}).get("executing", 0)

    # ════════════════════════════════════════════
    #  Type helpers
    # ════════════════════════════════════════════

    def get_executor_type(self, type_id: str) -> str:
        """Get the configured executor type for this entity type.

        Returns:
            "streaming", "agent", "default", or "" (same as default).
        """
        td = self._registry.get(type_id)
        if td:
            return td.lifecycle.executor or "default"
        return "default"

    def get_context_builder_name(self, type_id: str) -> str:
        """Get the configured context builder name for this entity type."""
        td = self._registry.get(type_id)
        if td:
            return td.lifecycle.context_builder
        return ""

    def has_lifecycle(self, type_id: str) -> bool:
        """Check if this type has an active lifecycle state machine."""
        td = self._registry.get(type_id)
        if td:
            return td.lifecycle.has_lifecycle
        return False

    # ════════════════════════════════════════════
    #  Create with lifecycle
    # ════════════════════════════════════════════

    def create_active(self, type_id: str, title: str, *,
                      description: str = "",
                      data: Optional[Dict[str, Any]] = None,
                      parent_id: Optional[int] = None) -> Optional[int]:
        """Create an entity with lifecycle status from registry config.

        Uses the initial_status from LifecycleConfig. For active types
        this is typically "created" (waiting for execution).

        Args:
            type_id:     Entity type.
            title:       Entry title.
            description: Entry description.
            data:        Additional data dict.
            parent_id:   Parent entity ID (for parent chain).

        Returns:
            Created entry ID, or None on failure.
        """
        td = self._registry.get(type_id)
        initial_status = "done"
        if td and td.lifecycle.enabled:
            initial_status = td.lifecycle.initial_status

        result = self._em.add_entry(
            type_id, title,
            description=description,
            data=data,
            status=initial_status,
            parent_id=parent_id,
        )
        if result and result.get("success"):
            return result["entry"]["id"]
        return None

    def __repr__(self) -> str:
        active = [
            td.type_id for td in self._registry.with_lifecycle()
            if td.lifecycle.has_lifecycle
        ]
        return f"EntityLifecycle(active_types={active!r})"
