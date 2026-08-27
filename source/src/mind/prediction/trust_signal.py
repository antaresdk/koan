"""PRED-2 — calibration через trust_signal.

Cross-cutting calibration layer: Confidence of any predictor (rule / LLM /
learnable) is multiplied by a `TrustSignal` derived from actual user
feedback. Unlike `calibration.confidence_multiplier` which only knows
about a single rule, `TrustSignal` combines:

- per-(rule_name, area_id) pair score (most specific),
- per-rule fallback (any area),
- per-area fallback (any rule),
- global score (anything),
- recency: exponential time-decay so old feedback fades.

The output is a single multiplier in [TRUST_MIN_MULTIPLIER, 1.0]; the
caller multiplies a `Candidate.confidence` by it.

Pure / stateless: builds an index once from a feedback sequence, then
calibrates candidates without touching any storage.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Iterable

from .calibration import (
    FeedbackRecord,
    VERDICT_USEFUL,
    VERDICT_USEFUL_LATER,
    VERDICT_USELESS,
    VERDICT_WRONG_TIME,
    normalize_verdict,
)
from .predictors import Candidate


# ── tunables ────────────────────────────────────────────────────────


# Below this many samples we trust the base confidence (multiplier = 1.0).
TRUST_MIN_SAMPLES = 3
# Even the worst signal cannot fully silence a candidate.
TRUST_MIN_MULTIPLIER = 0.2
# wrong_time penalised softer than useless, useful_later softer-positive.
WRONG_TIME_WEIGHT = 0.5
USEFUL_LATER_WEIGHT = 0.5
# Exponential time-decay applied to feedback weight at index-build time.
DEFAULT_HALF_LIFE_SEC = 14 * 24 * 3600  # two weeks
# Empty sentinel keys — used internally; do not collide with real ids.
_ANY = "__any__"


# ── data structures ─────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TrustSignal:
    """Aggregated feedback weights for one bucket (rule, area, or pair).

    Counts are *weighted* (after time-decay), not raw.
    `samples` is rounded weighted total; `score` ∈ [0,1] is the smoothed
    useful share.
    """

    key: tuple[str, str]                  # (rule_name, area_id)
    samples: float = 0.0
    useful: float = 0.0
    useless: float = 0.0
    wrong_time: float = 0.0
    useful_later: float = 0.0
    score: float = 1.0
    extra: dict = field(default_factory=dict)

    @property
    def has_signal(self) -> bool:
        return self.samples >= TRUST_MIN_SAMPLES

    @property
    def multiplier(self) -> float:
        if not self.has_signal:
            return 1.0
        return max(TRUST_MIN_MULTIPLIER, min(1.0, self.score))


@dataclass(frozen=True, slots=True)
class TrustSignalIndex:
    """Per-bucket lookup. Build via `TrustSignalIndex.from_feedback()`."""

    buckets: dict[tuple[str, str], TrustSignal] = field(default_factory=dict)
    half_life_sec: float = DEFAULT_HALF_LIFE_SEC
    built_at_ts: float = 0.0

    # ── lookup ──────────────────────────────────────────────────

    def lookup(self, rule_name: str, area_id: str) -> TrustSignal | None:
        rn = (rule_name or "").strip()
        aid = (area_id or "").strip()
        for key in ((rn, aid), (rn, _ANY), (_ANY, aid), (_ANY, _ANY)):
            sig = self.buckets.get(key)
            if sig is not None and sig.has_signal:
                return sig
        return None

    # ── calibration ─────────────────────────────────────────────

    def multiplier_for(self, rule_name: str, area_id: str) -> float:
        sig = self.lookup(rule_name, area_id)
        return sig.multiplier if sig is not None else 1.0

    def calibrate(self, candidate: Candidate) -> Candidate:
        mult = self.multiplier_for(candidate.rule_name, candidate.area_id)
        if mult == 1.0:
            return candidate
        new_conf = max(0.0, min(1.0, candidate.confidence * mult))
        # Preserve original evidence; record the trust effect for audit.
        new_evidence = dict(candidate.evidence)
        new_evidence["trust_multiplier"] = round(mult, 4)
        return replace(candidate, confidence=new_conf, evidence=new_evidence)

    def calibrate_many(
        self, candidates: Iterable[Candidate]
    ) -> tuple[Candidate, ...]:
        return tuple(self.calibrate(c) for c in candidates)

    # ── build ───────────────────────────────────────────────────

    @classmethod
    def from_feedback(
        cls,
        feedback: Iterable[FeedbackRecord],
        *,
        now_ts: float | None = None,
        half_life_sec: float = DEFAULT_HALF_LIFE_SEC,
    ) -> "TrustSignalIndex":
        """Aggregate feedback into a 4-level lookup index.

        Each record is fanned out to 4 buckets: (rule, area), (rule, ANY),
        (ANY, area), (ANY, ANY). Records with no rule_name still feed the
        ANY-rule buckets — useful for LLM predictions.
        Time decay: weight = 0.5 ** (age / half_life_sec). If feedback has
        no `ts`/`now_ts`, weight = 1.0.
        """
        half_life = float(half_life_sec) if half_life_sec > 0.0 else 0.0
        now = float(now_ts) if now_ts is not None else 0.0
        # accumulator per key
        acc: dict[tuple[str, str], dict[str, float]] = {}

        def _bump(key: tuple[str, str], verdict: str, weight: float) -> None:
            slot = acc.setdefault(
                key,
                {"samples": 0.0, "useful": 0.0, "useless": 0.0,
                 "wrong_time": 0.0, "useful_later": 0.0},
            )
            slot["samples"] += weight
            if verdict in slot and verdict != "samples":
                slot[verdict] += weight

        for fb in feedback:
            if not isinstance(fb, FeedbackRecord):
                continue
            v = normalize_verdict(fb.verdict)
            if not v:
                continue
            # time-decay weight (delay_sec is relative to prediction, not now;
            # we don't have absolute ts on FeedbackRecord, so weight = 1.0
            # unless caller injects ts via `extra`-style hooks). Kept here so
            # future feedback formats can plug in.
            weight = 1.0
            ts = float(getattr(fb, "ts", 0.0) or 0.0)
            if half_life > 0.0 and now > 0.0 and ts > 0.0 and ts < now:
                age = max(0.0, now - ts)
                weight = 0.5 ** (age / half_life)
                if weight <= 0.0:
                    continue

            rn = (fb.rule_name or "").strip() or _ANY
            aid = (fb.area_id or "").strip() or _ANY
            _bump((rn, aid), v, weight)
            if rn != _ANY:
                _bump((rn, _ANY), v, weight)
            if aid != _ANY:
                _bump((_ANY, aid), v, weight)
            _bump((_ANY, _ANY), v, weight)

        buckets: dict[tuple[str, str], TrustSignal] = {}
        for key, slot in acc.items():
            score = _compute_score(
                useful=slot["useful"],
                useful_later=slot["useful_later"],
                useless=slot["useless"],
                wrong_time=slot["wrong_time"],
            )
            buckets[key] = TrustSignal(
                key=key,
                samples=round(slot["samples"], 4),
                useful=round(slot["useful"], 4),
                useless=round(slot["useless"], 4),
                wrong_time=round(slot["wrong_time"], 4),
                useful_later=round(slot["useful_later"], 4),
                score=score,
            )

        return cls(
            buckets=buckets,
            half_life_sec=half_life,
            built_at_ts=now,
        )


# ── helpers ─────────────────────────────────────────────────────────


def _compute_score(
    *,
    useful: float,
    useful_later: float,
    useless: float,
    wrong_time: float,
) -> float:
    """Smoothed useful share in [0, 1]."""
    pos = useful + USEFUL_LATER_WEIGHT * useful_later
    neg = useless + WRONG_TIME_WEIGHT * wrong_time
    denom = pos + neg
    if denom <= 0.0:
        return 1.0
    raw = pos / denom
    if math.isnan(raw):
        return 1.0
    return max(0.0, min(1.0, raw))


__all__ = [
    "TRUST_MIN_SAMPLES",
    "TRUST_MIN_MULTIPLIER",
    "WRONG_TIME_WEIGHT",
    "USEFUL_LATER_WEIGHT",
    "DEFAULT_HALF_LIFE_SEC",
    "TrustSignal",
    "TrustSignalIndex",
    "VERDICT_USEFUL",
    "VERDICT_USEFUL_LATER",
    "VERDICT_USELESS",
    "VERDICT_WRONG_TIME",
]
