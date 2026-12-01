# Vendored-From: https://github.com/topoteretes/cognee
# Commit: 4053f6cc5536757f26a3665eed95c50088e6dc0b
# Path: cognee/infrastructure/databases/unified/provenance_delete_planner.py#L57-L59; #L73-L236
# SPDX-License-Identifier: Apache-2.0
# Copyright 2024 Topoteretes UG
# Copyright © 2024 Topoteretes UG. (haftungsbeschränkt), Schonehauser Allee 163, Berlin.
# Modified-By-Koan: sync SQLite contributions/run joins and opaque item IDs;
# callbacks replace graph/vector engines; pure shared-artifact cleanup plan;
# no best-effort swallowing; caller owns transaction, durable phases and receipts.
"""Retry-safe source-ref removal primitives adapted from Cognee (VB-04).

The borrowed ordering preserves orphan provenance until the hard delete succeeds.
Delete intents, read barriers, tombstones, source rows and physical storage
reclaim are coordinator responsibilities, outside this low-level adaptation.
"""

import sqlite3
from dataclasses import dataclass
from typing import Callable, Iterable


@dataclass(frozen=True)
class RemovalPlan:
    orphan_item_ids: tuple[str, ...]
    surviving_item_ids: tuple[str, ...]

    @property
    def matched(self) -> bool:
        return bool(self.orphan_item_ids or self.surviving_item_ids)


def _is_unowned(current_refs: list[str], removed_refs: list[str]) -> bool:
    """True when removing ``removed_refs`` leaves no owning source ref."""
    return len(set(current_refs) - set(removed_refs)) == 0


_SOURCE_SUPPORT_SQL = """
SELECT DISTINCT c.item_id, r.source_id
FROM contributions AS c JOIN extraction_runs AS r ON r.id = c.run_id
WHERE c.item_id IN (
    SELECT owned.item_id FROM contributions AS owned
    JOIN extraction_runs AS ownrun ON ownrun.id = owned.run_id
    WHERE ownrun.source_id = ?
)
ORDER BY c.item_id, r.source_id
"""


def plan_source_removal(connection: sqlite3.Connection, source_id: str) -> RemovalPlan:
    """Partition matched current contribution owners into delete versus detach."""
    if not isinstance(source_id, str) or not source_id:
        raise ValueError("source_removal_scope_required")
    refs_by_item = {}
    cursor = connection.execute(_SOURCE_SUPPORT_SQL, (source_id,))
    try:
        for item_id, owner in cursor:
            refs_by_item.setdefault(item_id, []).append(owner)
    finally:
        cursor.close()
    unowned, surviving = [], []
    for item_id, refs in refs_by_item.items():
        if _is_unowned(refs, [source_id]):
            unowned.append(item_id)
        else:
            surviving.append(item_id)
    return RemovalPlan(tuple(unowned), tuple(surviving))


_DETACH_SURVIVING_SQL = """
DELETE FROM contributions
WHERE item_id = ?
  AND run_id IN (SELECT id FROM extraction_runs WHERE source_id = ?)
  AND EXISTS (
      SELECT 1 FROM contributions AS other
      JOIN extraction_runs AS other_run ON other_run.id = other.run_id
      WHERE other.item_id = contributions.item_id AND other_run.source_id <> ?
  )
"""


def detach_surviving_source_refs(connection: sqlite3.Connection, source_id: str,
                                 plan: RemovalPlan) -> int:
    """Detach only targeted refs on survivors; keep orphan refs discoverable.

    The SQL rechecks other-source support, so a stale survivor plan cannot strip
    the last ownership ref. The surrounding coordinator owns the write lock.
    """
    if not isinstance(source_id, str) or not source_id:
        raise ValueError("source_removal_scope_required")
    removed = 0
    for item_id in plan.surviving_item_ids:
        cursor = connection.execute(_DETACH_SURVIVING_SQL, (item_id, source_id, source_id))
        try:
            removed += cursor.rowcount
        finally:
            cursor.close()
    return removed


def orphaned_shared_artifacts(deleted_refs: Iterable[str],
                              remaining_refs: Iterable[str]) -> tuple[str, ...]:
    """Post-delete shared cleanup uses the truly orphaned set, never all deleted.

    Mirrors Cognee's shared EdgeType cleanup after the graph delete. The caller
    supplies opaque artifact refs instead of relationship text or graph models.
    """
    remaining = set(remaining_refs)
    return tuple(sorted({ref for ref in deleted_refs if ref not in remaining}))


DeleteItems = Callable[[sqlite3.Connection, tuple[str, ...]], None]


def execute_source_ref_removal(connection: sqlite3.Connection, source_id: str, *,
                              delete_derived: DeleteItems, delete_orphans: DeleteItems,
                              cleanup_shared: DeleteItems | None = None) -> RemovalPlan:
    """Execute borrowed derived→survivor-detach→hard-delete→shared-cleanup order.

    Both deletion callbacks must be idempotent. Failures propagate, preserving
    the caller's ability to roll back or retry a durable phase. This convenience
    function requires a transaction; phased coordinators use the primitives
    separately with their own transaction and receipt for every durable step.
    """
    if not connection.in_transaction:
        raise ValueError("source_removal_transaction_required")
    plan = plan_source_removal(connection, source_id)
    if plan.orphan_item_ids:
        delete_derived(connection, plan.orphan_item_ids)
    detach_surviving_source_refs(connection, source_id, plan)
    if plan.orphan_item_ids:
        delete_orphans(connection, plan.orphan_item_ids)
        if cleanup_shared is not None:
            cleanup_shared(connection, plan.orphan_item_ids)
    return plan
