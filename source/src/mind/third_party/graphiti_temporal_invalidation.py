# Vendored-From: https://github.com/getzep/graphiti
# Commit: 3a8a78c997a07cceeb3411ede533b0f342d71c64
# Path: graphiti_core/utils/maintenance/edge_operations.py#L748-L783
# SPDX-License-Identifier: Apache-2.0
# Copyright 2024, Zep Software, Inc.
# Modified-By-Koan: immutable revisions and explicit decisions; injected clock
# and partial time ordering; equal/unknown times remain unresolved; no SDK types.
"""Forward temporal invalidation of already identified contradictions (VB-06)."""

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class TemporalDecision:
    """A candidate and, only when justified, its replacement revision."""

    original: object
    reason: str
    revision: object | None = None


def resolve_edge_contradictions(resolved_edge, invalidation_candidates, *, clock, compare,
                                qualify=None):
    """Return decisions without mutating any input or discovering contradictions.

    Candidates are frozen dataclasses supplied by the caller. ``compare(a, b)``
    returns -1, 0, 1, or None for unknown ordering on the caller's time axis.
    ``clock`` supplies system time once per batch that actually closes an edge.
    ``qualify(new, old)`` may reject inconsistent complete endpoint contexts;
    pairwise comparisons alone cannot detect a changed clock lifetime.
    Like upstream, an older incoming edge does not invalidate a newer candidate.
    """
    decisions = []
    now = None
    for edge in invalidation_candidates:
        if edge.expired_at is not None:
            decisions.append(TemporalDecision(edge, "already_expired"))
            continue
        if qualify is not None and not qualify(resolved_edge, edge):
            decisions.append(TemporalDecision(edge, "time_unknown"))
            continue
        order = compare(edge.valid_at, resolved_edge.valid_at)
        if order is None:
            decisions.append(TemporalDecision(edge, "time_unknown"))
            continue

        # (Edge invalid before new edge becomes valid) or the converse.
        ends = []
        if edge.invalid_at is not None:
            ends.append(compare(edge.invalid_at, resolved_edge.valid_at))
        if resolved_edge.invalid_at is not None:
            ends.append(compare(resolved_edge.invalid_at, edge.valid_at))
        if any(end is not None and end <= 0 for end in ends):
            decisions.append(TemporalDecision(edge, "disjoint"))
        elif any(end is None for end in ends):
            decisions.append(TemporalDecision(edge, "time_unknown"))
        elif order == 0:
            decisions.append(TemporalDecision(edge, "conflict_candidate"))
        elif order > 0:
            decisions.append(TemporalDecision(edge, "new_precedes_candidate"))
        else:
            if now is None:
                now = clock()
            revision = replace(edge, revision=edge.revision + 1,
                               invalid_at=resolved_edge.valid_at, expired_at=now)
            decisions.append(TemporalDecision(edge, "invalidated", revision))
    return tuple(decisions)
