# Vendored-From: https://github.com/Graphify-Labs/graphify
# Commit: d4a5b323ef8501518b82c58a05fe21b35ce24992
# Path: graphify/build.py#L2556-L2631; graphify/build.py#L2634-L2775
# SPDX-License-Identifier: Apache-2.0 AND MIT
# Copyright 2026 Safi Shamsi and the Graphify contributors.
# Copyright (c) 2026 Safi Shamsi
# Modified-By-Koan: pure immutable tuple plan; explicit source/layer ownership and status;
# complete-only replacement, partial dedup-add; no graph, path matching or prune.
"""Plan tier-scoped replacement without mutating a graph or deleting items (VB-01)."""

from dataclasses import dataclass
from typing import Iterable


Contribution = tuple[str, str, str, str, int | None]


@dataclass(frozen=True)
class ContributionPlan:
    retained: tuple[Contribution, ...]
    removed: tuple[Contribution, ...]
    added: tuple[Contribution, ...]

    @property
    def merged(self) -> tuple[Contribution, ...]:
        return self.retained + self.added


def _unique(rows: Iterable[Contribution]) -> tuple[Contribution, ...]:
    unique = {}
    for raw in rows:
        row = tuple(raw)
        if (len(row) != 5 or any(not isinstance(value, str) or not value
                                for value in row[:4])
                or row[3] not in ("occurrence", "revision")
                or (row[3] == "occurrence" and row[4] is not None)
                or (row[3] == "revision" and type(row[4]) is not int)):
            raise ValueError("contribution_invalid")
        unique[row] = None
    return tuple(unique)


def plan_contributions(existing: Iterable[Contribution], incoming: Iterable[Contribution], *,
                       source_id: str, layer: str, status: str) -> ContributionPlan:
    """Replace only explicitly owned complete scope; partial adds, failure retains.

    Complete replacement works even with no new rows. No ownership is inferred
    from an incoming item, and there is deliberately no deletion/prune argument.
    The caller retains each existing row's run identity for ``retained`` rows.
    """
    if (not isinstance(source_id, str) or not source_id
            or not isinstance(layer, str) or not layer):
        raise ValueError("contribution_scope_required")
    if status not in ("complete", "partial", "failed", "deferred"):
        raise ValueError("contribution_status_invalid")
    old, new = _unique(existing), _unique(incoming)
    if any(row[:2] != (source_id, layer) for row in new):
        raise ValueError("contribution_scope_mismatch")
    if status in ("failed", "deferred"):
        return ContributionPlan(old, (), ())
    if status == "complete":
        retained = tuple(row for row in old if row[:2] != (source_id, layer))
        removed = tuple(row for row in old if row[:2] == (source_id, layer))
        return ContributionPlan(retained, removed, new)
    present = set(old)
    return ContributionPlan(old, (), tuple(row for row in new if row not in present))
