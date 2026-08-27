"""Phase 1 closure — canonical execution-memory substrates.

Resource-graph rollout has settled four distinct memory surfaces. Each owns
a different phase of an action's lifetime and lives in a different sink so
they cannot contaminate each other's invariants. This module is the single
source of truth for those substrate identifiers and (for the disk-backed
ones) their file paths under ``<data_root>/_resource_graph/``.

Higher-level docs and tests reference these constants instead of repeating
filenames or descriptions inline.
"""
from __future__ import annotations

from typing import Mapping

# Shared parent directory under data_root.
RESOURCE_GRAPH_DIRNAME: str = "_resource_graph"

# ── Substrate identifiers ────────────────────────────────────────────── #

#: In-process bounded ring buffer of perception/system signals consumed by
#: episodes/world_facts. NOT persisted — survival across restarts is
#: intentionally not a property of this substrate.
SUBSTRATE_SIGNAL_WINDOW: str = "signal_window"

#: Append-only NDJSON ingress trace for every public tool call. One row per
#: call with operation_id, tool, actor, args_keys, started_at, outcome.
#: Written ALWAYS (regardless of graph_processing_mode) by ``GraphIngress``
#: via ``ResourceOperationLedger``.
SUBSTRATE_OPERATION_LEDGER: str = "operation_ledger"

#: Before/after observation packet for ``bounded_sync`` / ``full_world_loop``
#: tools. Captured by ``GraphGateway`` and written via ``ExecutionEnvelopeStore``.
#: Skipped entirely for ``ingress_only`` tools (gating in
#: ``execution_envelope.should_emit_envelope``).
SUBSTRATE_EXECUTION_ENVELOPE: str = "execution_envelope"

#: Outcome reconciliation + route memory + blockers/verifications recorded
#: alongside an envelope by ``GraphGateway`` via ``GraphEvidenceStore``.
#: Same gating as the envelope (skipped for ``ingress_only``).
SUBSTRATE_GRAPH_EVIDENCE: str = "graph_evidence"

#: Routing layer that moves rich projections (feed/context/journal/tasks)
#: out of the gateway critical path. NOT a sink of its own — it dispatches
#: into the same envelope/evidence sinks asynchronously.
SUBSTRATE_ASYNC_PROJECTION: str = "async_projection"


CANONICAL_SUBSTRATES: tuple[str, ...] = (
    SUBSTRATE_SIGNAL_WINDOW,
    SUBSTRATE_OPERATION_LEDGER,
    SUBSTRATE_EXECUTION_ENVELOPE,
    SUBSTRATE_GRAPH_EVIDENCE,
    SUBSTRATE_ASYNC_PROJECTION,
)

# ── Persistent sink filenames (relative to RESOURCE_GRAPH_DIRNAME) ───── #

OPERATION_LEDGER_FILENAME: str = "operations.jsonl"
EXECUTION_ENVELOPE_FILENAME: str = "envelopes.jsonl"
GRAPH_EVIDENCE_FILENAME: str = "evidence.jsonl"


#: Mapping of every disk-backed substrate to its dedicated NDJSON file.
#: ``signal_window`` and ``async_projection`` are deliberately absent — they
#: are not on-disk substrates.
PERSISTENT_SINKS: Mapping[str, str] = {
    SUBSTRATE_OPERATION_LEDGER: OPERATION_LEDGER_FILENAME,
    SUBSTRATE_EXECUTION_ENVELOPE: EXECUTION_ENVELOPE_FILENAME,
    SUBSTRATE_GRAPH_EVIDENCE: GRAPH_EVIDENCE_FILENAME,
}


__all__ = [
    "RESOURCE_GRAPH_DIRNAME",
    "SUBSTRATE_SIGNAL_WINDOW",
    "SUBSTRATE_OPERATION_LEDGER",
    "SUBSTRATE_EXECUTION_ENVELOPE",
    "SUBSTRATE_GRAPH_EVIDENCE",
    "SUBSTRATE_ASYNC_PROJECTION",
    "CANONICAL_SUBSTRATES",
    "OPERATION_LEDGER_FILENAME",
    "EXECUTION_ENVELOPE_FILENAME",
    "GRAPH_EVIDENCE_FILENAME",
    "PERSISTENT_SINKS",
]
