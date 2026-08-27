"""
Lifecycle Manager — Этап F1: Generic stuck recovery + heartbeat.

Orchestrates lifecycle recovery across ALL entity types that have
LifecycleConfig.enabled with a non-zero stuck_timeout.

Two recovery strategies:
    - stuck_timeout: executing entries with no recent activity → failed
    - startup recovery: all executing entries → failed (no timeout check)

Heartbeat: executors call heartbeat() periodically to update
data.last_heartbeat, which is checked by recover_stuck().

Usage:
    from lifecycle_manager import LifecycleManager

    lm = LifecycleManager(entity_manager, registry)
    recovered = lm.startup_recovery()   # at process start
    recovered = lm.recover_stuck()      # periodic (every N minutes)
    lm.heartbeat("reflections", 42)     # in executor loop
"""
from __future__ import annotations

import time
from typing import Any, Optional


def _parse_timestamp(ts: Optional[str]) -> Optional[float]:
    """Parse a '%Y-%m-%d %H:%M:%S' string into epoch seconds."""
    if not ts:
        return None
    try:
        return time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None


class LifecycleManager:
    """Orchestrates stuck recovery and heartbeat across all entity types.

    Works with EntityManager + EntityRegistry to find and recover
    entities that have been stuck in 'executing' state for too long.
    """

    __slots__ = ("_em", "_registry")

    def __init__(self, entity_manager, registry):
        """
        Args:
            entity_manager: EntityManager with transition/list_by_status.
            registry:       EntityRegistry with lifecycle configs.
        """
        self._em = entity_manager
        self._registry = registry

    # ════════════════════════════════════════════
    #  Heartbeat
    # ════════════════════════════════════════════

    def heartbeat(self, type_id: str, entry_id: int) -> None:
        """Update heartbeat timestamp for an in-progress entity.

        Executors should call this periodically (every heartbeat_interval
        seconds) to signal that they are still working on the entity.
        """
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        self._em.update_entry(
            type_id, entry_id,
            data={"last_heartbeat": now},
        )

    # ════════════════════════════════════════════
    #  Recovery
    # ════════════════════════════════════════════

    def recover_stuck(self) -> dict[str, list[int]]:
        """Recover stuck entities across ALL lifecycle-enabled types.

        For each type with lifecycle.stuck_timeout > 0:
        - Finds all entries with status='executing'
        - Checks elapsed time since last_heartbeat or started_at
        - If elapsed > stuck_timeout → transitions to 'failed'

        Returns:
            Dict mapping type_id → list of recovered entry IDs.
            Only types with recovered entries are included.
        """
        recovered: dict[str, list[int]] = {}
        for td in self._registry.with_lifecycle():
            timeout = td.lifecycle.stuck_timeout
            if timeout <= 0:
                continue
            ids = self._recover_type(td.type_id, timeout)
            if ids:
                recovered[td.type_id] = ids
        return recovered

    def startup_recovery(self) -> dict[str, list[int]]:
        """Recover ALL executing entities at process startup.

        Unlike recover_stuck(), this does NOT check timeouts — any entry
        left in 'executing' state at startup is assumed to be from a
        crashed process and is marked as failed.

        Returns:
            Dict mapping type_id → list of recovered entry IDs.
        """
        recovered: dict[str, list[int]] = {}
        for td in self._registry.with_lifecycle():
            if td.lifecycle.stuck_timeout <= 0:
                continue
            ids = self._recover_type(td.type_id, timeout=0)
            if ids:
                recovered[td.type_id] = ids
        return recovered

    def active_types(self) -> list[str]:
        """Type IDs with lifecycle enabled and stuck_timeout > 0."""
        return [
            td.type_id
            for td in self._registry.with_lifecycle()
            if td.lifecycle.stuck_timeout > 0
        ]

    def stats(self) -> dict[str, Any]:
        """Status summary across all monitored types."""
        result: dict[str, Any] = {
            "monitored_types": [],
            "total_executing": 0,
        }
        for td in self._registry.with_lifecycle():
            if td.lifecycle.stuck_timeout <= 0:
                continue
            counts_result = self._em.count_by_status(td.type_id)
            counts = counts_result.get("counts", {}) if counts_result.get("success") else {}
            executing = counts.get("executing", 0)
            result["monitored_types"].append({
                "type_id": td.type_id,
                "stuck_timeout": td.lifecycle.stuck_timeout,
                "heartbeat_interval": td.lifecycle.heartbeat_interval,
                "executing": executing,
            })
            result["total_executing"] += executing
        return result

    # ════════════════════════════════════════════
    #  Internals
    # ════════════════════════════════════════════

    def _recover_type(
        self,
        type_id: str,
        timeout: int,
    ) -> list[int]:
        """Recover stuck entries for a single type.

        Args:
            type_id:  Entity type to scan.
            timeout:  Seconds threshold. 0 = recover ALL executing
                      (startup mode, no timeout check).

        Returns:
            List of entry IDs that were recovered (transitioned to failed).
        """
        result = self._em.list_by_status(type_id, "executing", limit=1000)
        if not result or not result.get("success"):
            return []

        items = result.get("items", [])
        if not items:
            return []

        now = time.time()
        recovered_ids: list[int] = []

        # Lookup type lifecycle config (for requeue strategy).
        td = self._registry.get(type_id) if self._registry else None
        lc = td.lifecycle if td else None
        requeue = bool(getattr(lc, "recovery_requeue", False))
        max_retries = int(getattr(lc, "recovery_max_retries", 3) or 3)

        for item in items:
            if timeout > 0:
                # Check elapsed time
                elapsed = self._elapsed_since_activity(item, now)
                if elapsed is not None and elapsed <= timeout:
                    continue
                # elapsed is None (no timestamps) → treat as stuck
                elapsed_str = str(int(elapsed)) if elapsed is not None else "unknown"
                error_msg = (
                    f"Stuck recovery: no activity for {elapsed_str}s "
                    f"(timeout: {timeout}s)"
                )
            else:
                # Startup mode — recover all
                error_msg = "Stuck recovery: process restart"

            entry_id = item["id"]
            data = item.get("data") or {}
            recovery_count = int(data.get("recovery_count", 0) or 0)

            if requeue and recovery_count < max_retries:
                if self._requeue_entry(
                    type_id, entry_id, recovery_count, error_msg,
                ):
                    recovered_ids.append(entry_id)
                continue

            # Either requeue is off or retry budget exhausted → fail.
            try:
                r = self._em.transition(
                    type_id, entry_id, "failed", error=error_msg,
                )
                if r and r.get("success"):
                    recovered_ids.append(entry_id)
            except ValueError:
                pass

        return recovered_ids

    def _requeue_entry(
        self,
        type_id: str,
        entry_id: int,
        recovery_count: int,
        reason: str,
    ) -> bool:
        """Push an interrupted/stuck entry back into the pending queue.

        Path: executing → cancelled → created. Increments
        ``data.recovery_count`` so future ticks can enforce a retry cap.
        Returns True if the entry was successfully requeued.
        """
        try:
            # Snapshot for audit; clear executing-side flags.
            self._em.update_entry(
                type_id, entry_id,
                data={
                    "recovery_count": recovery_count + 1,
                    "last_recovery_reason": reason,
                    "last_recovery_at": time.strftime(
                        "%Y-%m-%d %H:%M:%S",
                    ),
                    # Clear transient flags so the next consumer sees a
                    # clean pending item.
                    "reviewing": False,
                    "last_heartbeat": "",
                },
            )
            r1 = self._em.transition(
                type_id, entry_id, "cancelled", error=reason,
            )
            if not (r1 and r1.get("success")):
                return False
            r2 = self._em.transition(type_id, entry_id, "created")
            return bool(r2 and r2.get("success"))
        except (ValueError, Exception):
            return False

    @staticmethod
    def _elapsed_since_activity(
        item: dict[str, Any],
        now: float,
    ) -> Optional[float]:
        """Calculate seconds since last activity for an executing entry.

        Checks (in priority order):
            1. data.last_heartbeat (most recent signal from executor)
            2. started_at (when execution began)

        Returns:
            Elapsed seconds, or None if no timestamp available.
        """
        # Priority 1: heartbeat
        heartbeat_ts = item.get("data", {}).get("last_heartbeat")
        ts = _parse_timestamp(heartbeat_ts)
        if ts is not None:
            return now - ts

        # Priority 2: started_at
        started_ts = item.get("started_at")
        ts = _parse_timestamp(started_ts)
        if ts is not None:
            return now - ts

        # No timestamp at all → treat as stuck
        return None

    def __repr__(self) -> str:
        types = self.active_types()
        return f"LifecycleManager(types={types!r})"
