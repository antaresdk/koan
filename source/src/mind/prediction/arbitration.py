"""PRED-3 — three-source ensemble + arbitration.

Rule + LLM + Learnable predictors vote. Arbitration picks the winner per
`predicted_action`:

- **Rule wins on agreement.** If 2+ sources predict the same action, the
  rule one is kept; its confidence is *boosted* by an agreement bonus
  (capped at 1.0) and `evidence.agreement_sources` lists who agreed.
- **Best-of-source on solo predictions.** A unique action survives only if
  its confidence ≥ the per-source minimum threshold.
- **Source priority on ties** (same action, no rule): learnable >
  llm. Learnable is treated as more grounded since it's calibrated by
  feedback.
- **Per-area gating.** A `gate_fn(action, area_id) -> bool` may suppress
  a candidate after arbitration (e.g. for areas with all-useless
  feedback).
- **Cap on output.** `max_candidates` truncates the sorted-by-confidence
  result.

This is purely a combinator: the inputs come from existing predictors;
no training, no IO.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Callable, Sequence

from .predictors import Candidate


# ── tunables ────────────────────────────────────────────────────────


# Confidence floors — below these a unique candidate is dropped.
RULE_MIN_CONFIDENCE = 0.30
LLM_MIN_CONFIDENCE = 0.40
LEARNABLE_MIN_CONFIDENCE = 0.30

# Bonus applied to a winning candidate per *additional* agreeing source.
AGREEMENT_BONUS = 0.10

# Source priority when there is no rule prediction for an action.
_SOURCE_RANK = {"rule": 3, "learnable": 2, "llm": 1, "ensemble": 0}

# How many candidates may emerge from arbitration (sorted by confidence).
DEFAULT_MAX_CANDIDATES = 4


GateFn = Callable[[str, str], bool]


# ── result wrapper ──────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ArbitrationResult:
    """Outcome of one ensemble run."""

    candidates: tuple[Candidate, ...]
    dropped: tuple[Candidate, ...] = ()
    notes: dict = field(default_factory=dict)


# ── public API ──────────────────────────────────────────────────────


def ensemble_three(
    *,
    rule_candidates: Sequence[Candidate] = (),
    llm_candidates: Sequence[Candidate] = (),
    learnable_candidates: Sequence[Candidate] = (),
    gate_fn: GateFn | None = None,
    rule_min: float = RULE_MIN_CONFIDENCE,
    llm_min: float = LLM_MIN_CONFIDENCE,
    learnable_min: float = LEARNABLE_MIN_CONFIDENCE,
    agreement_bonus: float = AGREEMENT_BONUS,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
) -> ArbitrationResult:
    """Combine three predictor streams with arbitration.

    Returned candidates are sorted by descending confidence, ties broken
    by source priority (rule > learnable > llm) then by action name.
    """
    # 1. Bucket by predicted_action.
    buckets: dict[str, list[Candidate]] = defaultdict(list)
    seen_per_source: dict[tuple[str, str], bool] = {}

    def _add(c: Candidate) -> None:
        if not isinstance(c, Candidate):
            return
        if not c.predicted_action:
            return
        key = (c.source, c.predicted_action)
        if seen_per_source.get(key):
            # Within one source, same action: keep the higher confidence.
            existing = next(
                (b for b in buckets[c.predicted_action] if b.source == c.source),
                None,
            )
            if existing is not None and c.confidence > existing.confidence:
                buckets[c.predicted_action].remove(existing)
                buckets[c.predicted_action].append(c)
            return
        seen_per_source[key] = True
        buckets[c.predicted_action].append(c)

    for c in rule_candidates:
        _add(c)
    for c in learnable_candidates:
        _add(c)
    for c in llm_candidates:
        _add(c)

    chosen: list[Candidate] = []
    dropped: list[Candidate] = []

    for action, cands in buckets.items():
        winner, dropped_here = _arbitrate(
            cands,
            rule_min=rule_min,
            llm_min=llm_min,
            learnable_min=learnable_min,
            agreement_bonus=agreement_bonus,
        )
        dropped.extend(dropped_here)
        if winner is None:
            continue
        if gate_fn is not None and not gate_fn(action, winner.area_id):
            dropped.append(winner)
            continue
        chosen.append(winner)

    chosen.sort(
        key=lambda c: (
            -c.confidence,
            -_SOURCE_RANK.get(c.source, 0),
            c.predicted_action,
        )
    )

    if max_candidates >= 0:
        truncated = chosen[max_candidates:]
        chosen = chosen[:max_candidates]
        dropped.extend(truncated)

    notes = {
        "input_counts": {
            "rule": len(rule_candidates),
            "llm": len(llm_candidates),
            "learnable": len(learnable_candidates),
        },
        "kept": len(chosen),
        "dropped": len(dropped),
    }
    return ArbitrationResult(
        candidates=tuple(chosen),
        dropped=tuple(dropped),
        notes=notes,
    )


# ── arbitration core ────────────────────────────────────────────────


def _arbitrate(
    cands: Sequence[Candidate],
    *,
    rule_min: float,
    llm_min: float,
    learnable_min: float,
    agreement_bonus: float,
) -> tuple[Candidate | None, list[Candidate]]:
    """Pick at most one winner from candidates predicting the same action."""
    if not cands:
        return None, []

    # Map source → best candidate from that source.
    by_source: dict[str, Candidate] = {}
    for c in cands:
        cur = by_source.get(c.source)
        if cur is None or c.confidence > cur.confidence:
            by_source[c.source] = c

    sources_present = set(by_source.keys())

    # Pick base winner: rule > learnable > llm.
    if "rule" in by_source:
        base = by_source["rule"]
    elif "learnable" in by_source:
        base = by_source["learnable"]
    elif "llm" in by_source:
        base = by_source["llm"]
    else:
        # Unknown source — take highest confidence.
        base = max(cands, key=lambda c: c.confidence)

    # Apply confidence floor for the base source.
    floor = _floor_for(base.source, rule_min, llm_min, learnable_min)
    if base.confidence < floor and len(sources_present) <= 1:
        return None, list(cands)

    # Agreement bonus: count *other* sources voting for this action.
    agreeing = sources_present - {base.source}
    bonus = agreement_bonus * len(agreeing) if agreeing else 0.0
    new_conf = max(0.0, min(1.0, base.confidence + bonus))

    new_evidence = dict(base.evidence)
    new_evidence["agreement_sources"] = sorted(sources_present)
    if agreeing:
        new_evidence["agreement_bonus"] = round(bonus, 4)
    winner = replace(
        base,
        confidence=new_conf,
        source="ensemble" if agreeing else base.source,
        evidence=new_evidence,
    )

    # Everything else is dropped (kept for telemetry).
    dropped = [c for c in cands if c is not base]
    return winner, dropped


def _floor_for(
    source: str, rule_min: float, llm_min: float, learnable_min: float
) -> float:
    if source == "rule":
        return rule_min
    if source == "llm":
        return llm_min
    if source == "learnable":
        return learnable_min
    return 0.0


__all__ = [
    "RULE_MIN_CONFIDENCE",
    "LLM_MIN_CONFIDENCE",
    "LEARNABLE_MIN_CONFIDENCE",
    "AGREEMENT_BONUS",
    "DEFAULT_MAX_CANDIDATES",
    "ArbitrationResult",
    "ensemble_three",
    "GateFn",
]
