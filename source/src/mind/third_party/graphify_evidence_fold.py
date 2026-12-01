# Vendored-From: https://github.com/Graphify-Labs/graphify
# Commit: d4a5b323ef8501518b82c58a05fe21b35ce24992
# Path: graphify/build.py#L297-L312
# SPDX-License-Identifier: Apache-2.0 AND MIT
# Copyright 2026 Safi Shamsi and the Graphify contributors.
# Copyright (c) 2026 Safi Shamsi
# Modified-By-Koan: immutable explicit (item, source_occurrence, run) evidence keys;
# support counts replace graph provenance/also_seen; no confidence field.
"""Fold repeated evidence without increasing support (VB-02)."""

from typing import Iterable


EvidenceKey = tuple[str, str, str]


def fold_evidence(evidence: Iterable[EvidenceKey]) -> tuple[EvidenceKey, ...]:
    """Keep each explicit provenance identity once, in first-seen order."""
    kept = {}
    for raw in evidence:
        key = tuple(raw)
        if len(key) != 3 or any(not isinstance(part, str) or not part for part in key):
            raise ValueError("evidence_key_invalid")
        if key not in kept:
            kept[key] = None
    return tuple(kept)


def support_counts(evidence: Iterable[EvidenceKey]) -> dict[str, int]:
    counts = {}
    for item_id, _occurrence, _run in fold_evidence(evidence):
        counts[item_id] = counts.get(item_id, 0) + 1
    return counts
